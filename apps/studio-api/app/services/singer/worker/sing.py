"""Singing worker: runs in its own Python environment and process.

    python sing.py <models dir> <jobs.json>     sing and stop
    python sing.py <models dir> --serve         a jobs file per line on stdin

When it serves, the models wait in ordinary memory between renders (the
graphics card is free then), because loading takes longer than singing a line.
It stops by itself when nothing is asked for a while or the app closes.

1. LAION's MIDI-singing model (ACE-Step 1.5 XL) sings the notes and words,
   coloured by a few seconds of the reference voice; several takes per phrase.
2. Whisper and a pitch tracker judge the takes.
3. SoulX-Singer turns the best ones into the reference voice itself, with the
   pitch drawn towards the written notes when asked (autotune).

The first model also plays: a "band" job turns the MIDI band into a played
recording that follows its chords and beat.

Prints one JSON object per line: {"event": "progress"|"done"|"error", ...}.
All models come from the pinned files in models.json. Nothing is uploaded.
"""
from __future__ import annotations

import ctypes
import gc
import json
import os
import queue
import sys
import threading
import time
import traceback
from pathlib import Path

HOME = Path(sys.argv[1]).resolve()
sys.path[:0] = [str(Path(__file__).resolve().parents[1]),   # takes.py
                str(HOME / "laion/code"), str(HOME / "tok25/inference_code"),
                str(HOME / "soulx-code")]

import librosa  # noqa: E402
import numpy as np  # noqa: E402
import psutil  # noqa: E402
import pyworld  # noqa: E402
import soundfile as sf  # noqa: E402
import takes  # noqa: E402
import torch  # noqa: E402

DEV = torch.device("cuda")
BF = torch.bfloat16
ACE = HOME / "ace"
LANG = {"nl": "Dutch", "en": "English", "de": "German", "fr": "French"}
VOICE = {"male": "male warm baritone", "female": "female lyric soprano"}
TENOR = 61          # a man singing above this is told to be a tenor
STEPS = 25          # more steps were not audibly better in the listening test
STARTED = time.time()
TAIL = 0.8          # seconds of silence kept after the last note
VERSIONS = 3        # best takes kept per phrase, for the user to choose from
IDLE = 300          # seconds without work before a serving worker stops
SPARE_RAM = 6e9     # leave this much memory to the user's other programs
SERVE = "--serve" in sys.argv
_real_stdout = sys.stdout
sys.stdout = sys.stderr   # libraries print; stdout carries only our events


def say(event: str, **data) -> None:
    data["t"] = round(time.time() - STARTED, 1)
    print(json.dumps({"event": event, **data}), file=_real_stdout, flush=True)


def stamp(what: str) -> None:
    """Timing and memory in the worker log."""
    used = torch.cuda.memory_reserved() / 1e9
    left = torch.cuda.mem_get_info()[0] / 1e9
    print(f"[{time.time() - STARTED:6.1f}s] {what} ({used:.1f} GB in use, "
          f"{left:.1f} GB free; {spare() / 1e9:.1f} GB memory to spare)",
          file=sys.stderr, flush=True)


def spare() -> float:
    """Memory that can still be given away. Windows also reserves ordinary
    memory for everything on the graphics card and stops handing it out when
    RAM and page file together are promised, however much RAM looks free."""
    free_ram = psutil.virtual_memory().available
    if sys.platform != "win32":
        return free_ram

    class Status(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (n, ctypes.c_ulonglong) for n in (
                "ram", "free_ram", "all", "free", "space", "free_space",
                "more")]
    s = Status(size=ctypes.sizeof(Status))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)):
        return free_ram
    # what a render still puts on the card on top of what is there now
    to_come = max(7.5e9 - torch.cuda.memory_reserved(), 0)
    return min(free_ram, s.free - to_come)


def load_pt(path: Path):
    return torch.load(path, map_location="cpu", weights_only=True, mmap=True)


def free() -> None:
    gc.collect()
    torch.cuda.empty_cache()
    # torch also keeps the RAM that streamed blocks used (4 GB); give it back
    if hasattr(torch._C, "_host_emptyCache"):
        torch._C._host_emptyCache()


def leave_card(model) -> None:
    """weight_norm keeps the weights it computed as an ordinary attribute,
    which .to() forgets. They are computed again at the next use."""
    if isinstance(model, torch.nn.Module):
        for part in model.modules():
            for name, value in list(vars(part).items()):
                if torch.is_tensor(value) and value.is_cuda:
                    setattr(part, name, value.cpu())


class Shelf:
    """Models that wait in ordinary memory until they are needed again.

    Weights made or moved in inference mode cannot be moved outside it, so
    both happen in normal mode, whoever asks."""

    def __init__(self) -> None:
        self.models: dict = {}

    @torch.inference_mode(False)
    @torch.no_grad()
    def take(self, name: str, load):
        found = self.models.get(name)
        if found is None:
            return load()
        for m in found if isinstance(found, tuple) else (found,):
            m.to(DEV)
        return found

    @torch.inference_mode(False)
    @torch.no_grad()
    def back(self, name: str, model) -> None:
        if SERVE and (name in self.models
                      or spare() > SPARE_RAM + 3e9):
            for m in model if isinstance(model, tuple) else (model,):
                m.to("cpu")
                leave_card(m)
            self.models[name] = model
        free()

    def tidy(self) -> None:
        """Between renders: the user's other programs come first."""
        if spare() < SPARE_RAM:
            self.models.clear()
        free()


shelf = Shelf()
known: dict = {}       # small results that never change (reference latents)
later: list = []       # versions that still have to get their voice


# --- step 1: singing ---------------------------------------------------------

def load_vae():
    from diffusers import AutoencoderOobleck
    return AutoencoderOobleck.from_pretrained(
        ACE, subfolder="vae", torch_dtype=torch.float32).to(DEV).eval()


def load_bridge():
    """Melody audio -> the 25 Hz tokens the singing model was trained on."""
    import mn5_codec_models as mc
    from diffusers.pipelines.ace_step.modeling_ace_step import (
        AceStepAudioTokenDetokenizer, AceStepAudioTokenizer)
    from peft import PeftModel

    def weights(name: str) -> dict:
        d = load_pt(HOME / "tok25/weights" / name)
        for k in ("state_dict", "model_state_dict", "refiner_state_dict",
                  "bridge_state_dict", "model"):
            if isinstance(d, dict) and isinstance(d.get(k), dict):
                return d[k]
        return d

    detok = AceStepAudioTokenDetokenizer.from_pretrained(
        ACE, subfolder="audio_token_detokenizer", torch_dtype=torch.float32)
    detok = PeftModel.from_pretrained(
        detok, str(HOME / "tok25/weights/detok_lora")).merge_and_unload()
    refiner = mc.TemporalDetokRefiner()
    refiner.load_state_dict(weights("temporal_refiner.pt"))
    context = mc.FSQ6DBiGRUBridge()
    context.load_state_dict(weights("fsq_ctx_bridge.pt"))
    tok = AceStepAudioTokenizer.from_pretrained(
        ACE, subfolder="audio_tokenizer", torch_dtype=torch.float32)
    tok.load_state_dict(load_pt(HOME / "tok25/weights/best_f1a_25hz.pt")
                        ["tokenizer_state_dict"], strict=True)
    tok = mc.DifferentiableAceStepTokenizer(tok).to(DEV).eval()
    q = tok.tokenizer.quantizer.project_out
    return tok, mc.Stage2ConditioningBridge(
        q.weight, q.bias, detok, refiner, context, 1).to(DEV).eval()


def load_text():
    from diffusers.pipelines.ace_step.modeling_ace_step import \
        AceStepConditionEncoder
    from transformers import AutoModel
    te = AutoModel.from_pretrained(
        ACE, subfolder="text_encoder", torch_dtype=BF).to(DEV).eval()
    ce = AceStepConditionEncoder.from_config(
        AceStepConditionEncoder.load_config(ACE, subfolder="condition_encoder"))
    ce.load_state_dict({k: v.float() for k, v in
                        load_pt(HOME / "laion/cond_enc_bf16.pt").items()},
                       strict=True)
    return te, ce.to(DEV, torch.float32).eval()


def read_songs(jobs: list[dict]):
    """encode(), but what was read before is remembered: singing a line again
    asks for the same words and notes."""
    seen = known.setdefault("songs", {})

    def key(j: dict) -> str:
        return json.dumps([j.get(k) for k in (
            "lyrics", "notes", "lang", "bpm", "gender", "mood", "style",
            "ref")] + [Path(j["ref"]).stat().st_mtime if j.get("ref") else 0])
    new = [j for j in jobs if key(j) not in seen]
    if new:
        if len(seen) > 200:
            seen.clear()
            new = jobs
        known["blank"] = encode(new)
        for j in new:
            seen[key(j)] = {k: j[k] for k in ("dur", "T", "src", "cond")}
    for j in jobs:
        j.update(seen[key(j)])
    return known["blank"]


@torch.inference_mode()
def encode(jobs: list[dict]):
    import midi_dsp_synth as synth
    import mn5_codec_models as mc
    from transformers import AutoTokenizer

    vae = shelf.take("vae", load_vae)
    tok25, bridge = shelf.take("bridge", load_bridge)
    refs = known.setdefault("refs", {})
    stamp("melody models loaded")

    def latent(stereo: np.ndarray) -> torch.Tensor:
        z = vae.encode(torch.from_numpy(stereo).unsqueeze(0).to(DEV))
        return z.latent_dist.mode().transpose(1, 2).float()

    for j in jobs:
        j["dur"] = j["notes"][-1]["offset"] + TAIL
        j["T"] = t = int(round(j["dur"] * 25))
        guide = synth.render_midi_notes_48k(
            j["notes"], j["dur"], timbre="grand_piano", seed=9000)[:, :t * 1920]
        z = latent(guide)[:, :t]
        _, _, ids, _ = tok25.forward_latents(z, stride=1)
        j["src"] = bridge(ids.long(), t).cpu()
        if j.get("ref"):
            if j["ref"] not in refs:
                w = load_reference(j["ref"], 48000)
                refs[j["ref"]] = latent(np.stack([w, w]))[:, :300].cpu()
            j["ref_z"] = refs[j["ref"]]
    shelf.back("vae", vae)
    shelf.back("bridge", (tok25, bridge))
    del vae, tok25, bridge
    free()

    stamp("melodies read")
    tk = AutoTokenizer.from_pretrained(ACE, subfolder="tokenizer")

    te, ce = shelf.take("text", load_text)
    stamp("text models loaded")
    null = ce.null_condition_emb.clone().to(BF).cpu()
    silence = ce.silence_latent.clone()
    for j in jobs:
        key = synth.analyze_midi_notes(j["notes"], j["gender"])["keyscale"]
        # the wording the model was trained with: "<style> performance, ..."
        caption = (
            (f"{j['style']} performance, " if j.get("style") else "")
            + "Dry close-mic studio solo a cappella singing voice, "
            f"{voice_type(j)}, {LANG[j['lang']]} vocal performance, clear "
            "expressive human singing voice"
            + (" matching reference singer timbre" if j.get("ref") else "")
            + (f", {j['mood']}" if j.get("mood") else "") + ", no instruments")
        meta = (f"- bpm: {int(round(j['bpm']))}\n- timesignature: 4\n"
                f"- keyscale: {key}\n"
                f"- duration: {int(round(j['dur']))} seconds\n")
        text = tk([mc.SFT_GEN_PROMPT.format(mc.COVER_INSTRUCTION, caption, meta)],
                  truncation=True, max_length=280, return_tensors="pt").to(DEV)
        lyric = tk([f"# Languages\n{j['lang']}\n\n# Lyric\n[verse]\n"
                    + "\n".join(j["lyrics"]) + "<|endoftext|>"],
                   truncation=True, max_length=512, return_tensors="pt").to(DEV)
        ref = j["ref_z"].to(DEV) if j.get("ref") else silence[:, :75].float()
        hidden, _ = ce(
            text_hidden_states=te(input_ids=text.input_ids)
            .last_hidden_state.float(),
            text_attention_mask=text.attention_mask.bool(),
            lyric_hidden_states=te.get_input_embeddings()(
                lyric.input_ids).float(),
            lyric_attention_mask=lyric.attention_mask.bool(),
            refer_audio_acoustic_hidden_states_packed=ref,
            refer_audio_order_mask=torch.zeros(1, device=DEV, dtype=torch.long))
        j["cond"] = hidden.to(BF).cpu()
    silence = silence.to(BF).cpu()
    shelf.back("text", (te, ce))
    del te, ce
    free()
    return null, silence


class Dit:
    """The 8 GB model. Blocks that do not fit on the card stay in RAM and
    visit it one at a time, so an 8 GB card is enough. The weights are mapped
    from the file, so waiting costs hardly any memory of its own."""
    seconds = 20.0            # the longest piece it is going to play

    def __init__(self) -> None:
        from accelerate import init_empty_weights
        from diffusers import AceStepTransformer1DModel
        cfg = AceStepTransformer1DModel.load_config(ACE, subfolder="transformer")
        with init_empty_weights():
            m = AceStepTransformer1DModel.from_config(cfg)
        m.load_state_dict({k: v.to(BF) for k, v in
                           load_pt(HOME / "laion/dit_full_bf16.pt").items()},
                          strict=True, assign=True)
        self.model = m.eval()
        self.blocks = next(v for v in m.children()
                           if isinstance(v, torch.nn.ModuleList)
                           and len(v) == 32)
        inside = {id(p) for p in self.blocks.parameters()}
        self.rest = [[p, p.data] for p in m.parameters() if id(p) not in inside]
        self.home = [[[p, p.data] for p in b.parameters()] for b in self.blocks]
        self.streams = [False] * len(self.blocks)
        for i, b in enumerate(self.blocks):
            b.register_forward_pre_hook(lambda *_a, i=i: self._enter(i))
            b.register_forward_hook(lambda *_a, i=i: self._leave(i))

    def _enter(self, i: int) -> None:
        if self.streams[i]:
            for p, h in self.home[i]:
                p.data = h.to(DEV, non_blocking=True)

    def _leave(self, i: int) -> None:
        if self.streams[i]:
            for p, h in self.home[i]:
                p.data = h

    def to(self, where) -> "Dit":
        if str(where) == "cpu":
            for p, h in [*self.rest, *(x for b in self.home for x in b)]:
                p.data = h
            return self
        for p, h in self.rest:
            p.data = h.to(DEV)
        for name, buf in list(self.model.named_buffers()):
            if buf.device.type != "cuda":
                owner, _, leaf = name.rpartition(".")
                setattr(self.model.get_submodule(owner), leaf, buf.to(DEV))
        size = sum(h.numel() * h.element_size() for _, h in self.home[0])
        # Leave working memory free. When the card is full Windows quietly
        # moves data to system memory, and everything takes several times as
        # long. A longer piece needs more of it.
        work = 2.3e9 + 13e6 * max(0.0, Dit.seconds - 20)
        room = torch.cuda.mem_get_info()[0] - work
        resident = int(np.clip(room // size, 0, len(self.blocks)))
        for i, block in enumerate(self.home):
            self.streams[i] = i >= resident
            for x in block:
                if not self.streams[i]:
                    x[0].data = x[1].to(DEV)
                elif not x[1].is_pinned():
                    try:
                        x[1] = x[1].pin_memory()
                    except RuntimeError:
                        # the driver may refuse when memory is tight; it is
                        # only faster this way
                        pass
                    x[0].data = x[1]
        free()
        stamp(f"singing model loaded, {resident} of 32 blocks on the card")
        return self


def load_dit() -> Dit:
    return Dit().to(DEV)


@torch.inference_mode()
def sample(dit, j: dict, null, silence, seed: int, tick=None) -> torch.Tensor:
    from diffusers.guiders.adaptive_projected_guidance import (
        MomentumBuffer, normalized_guidance)
    t = j["T"]

    def conditions(cond, src):
        cond, src = cond.to(DEV), src.to(DEV, BF)
        context = torch.cat([src, torch.ones_like(src)], -1)
        return (torch.cat([context, context]),
                torch.cat([cond, null.to(DEV).expand(1, cond.shape[1], -1)]))
    context, enc = conditions(j["cond"], j["src"])
    x = torch.randn((1, t, 64), device=DEV,
                    generator=torch.Generator(DEV).manual_seed(seed)).to(BF)
    line = torch.linspace(1, 0, STEPS + 1, device=DEV)
    sigma = 3.0 * line / (1 + 2.0 * line)
    momentum = MomentumBuffer(momentum=-0.75)
    for i in range(STEPS):
        if "free" in j and i == round(STEPS * j["follow"]):
            # the notes and the beat are there; the sound is up to the words
            context, enc = conditions(*j["free"])
        a, b = float(sigma[i]), float(sigma[i + 1])
        tt = torch.tensor([a, a], device=DEV, dtype=BF)
        with torch.autocast("cuda", dtype=BF):
            out = dit(hidden_states=torch.cat([x, x]), timestep=tt,
                      timestep_r=tt, encoder_hidden_states=enc,
                      context_latents=context,
                      return_dict=False)[0]
        good, blank = out.chunk(2)
        v = normalized_guidance(
            pred_cond=good.float(), pred_uncond=blank.float(),
            guidance_scale=4.5, momentum_buffer=momentum, eta=0.0,
            norm_threshold=2.5, use_original_formulation=True, norm_dim=(1,))
        x = (x.float() + (b - a) * v.float()).to(BF)
        if tick:
            tick((i + 1) / STEPS)
    return x.float().cpu()


# --- step 2: judging ---------------------------------------------------------

def pitch(w: np.ndarray, sr: int, period_ms: float) -> np.ndarray:
    f0, _ = pyworld.harvest(w.astype(np.float64), sr, f0_floor=60,
                            f0_ceil=1100, frame_period=period_ms)
    return f0.astype(np.float32)


def load_ears():
    """Whisper in half precision: half the memory, twice as fast to move."""
    import whisper
    m = whisper.load_model(str(HOME / "whisper/large-v3-turbo.pt"),
                           device="cpu").half()
    for x in m.modules():            # these compute in full precision
        if isinstance(x, torch.nn.LayerNorm):
            x.float()
    return m.to(DEV)


def judge(whisper_model, wav48: np.ndarray, j: dict) -> dict:
    w = librosa.resample(wav48.mean(0), orig_sr=48000, target_sr=16000)
    heard = whisper_model.transcribe(
        w.astype(np.float32), language=j["lang"], temperature=0,
        condition_on_previous_text=False)["text"].strip()
    rms = librosa.feature.rms(y=w, frame_length=640, hop_length=160)[0]
    level = 20 * np.log10(rms / max(np.percentile(rms, 95), 1e-6) + 1e-6)
    wer, dropped, extra = takes.compare_words(" ".join(j["lyrics"]), heard)
    cents = takes.pitch_error_cents(pitch(w, 16000, 10.0), j["notes"])
    silent = takes.silent_share(level, j["notes"])
    return {"wer": round(wer, 3), "cents": round(cents, 1),
            "silent": round(silent, 3), "heard": heard,
            "dropped": dropped, "extra": extra,
            "penalty": round(takes.penalty(wer, cents, silent,
                                           dropped + extra), 1)}


# --- step 3: the voice itself ------------------------------------------------

def load_reference(path: str, sr: int, seconds: float = 12.0) -> np.ndarray:
    w, _ = librosa.load(path, sr=sr, mono=True)
    w, _ = librosa.effects.trim(w, top_db=35)
    w = w[:int(seconds * sr)]
    return (w / max(float(np.abs(w).max()), 1e-6) * 0.85).astype(np.float32)


def load_svc():
    import soulxsinger.models.modules.whisper_encoder as we
    import whisper as openai_whisper
    from omegaconf import OmegaConf
    from transformers import WhisperConfig, WhisperFeatureExtractor, WhisperModel

    def init(self, device=None):
        """Whisper-base encoder from the pinned local file, not from the hub."""
        self.fe = WhisperFeatureExtractor(feature_size=80)
        m = WhisperModel(WhisperConfig(
            d_model=512, encoder_layers=6, decoder_layers=6,
            encoder_attention_heads=8, decoder_attention_heads=8,
            encoder_ffn_dim=2048, decoder_ffn_dim=2048))
        names = [("blocks.", "layers."), ("attn_ln", "self_attn_layer_norm"),
                 ("mlp_ln", "final_layer_norm"),
                 ("attn.query", "self_attn.q_proj"),
                 ("attn.key", "self_attn.k_proj"),
                 ("attn.value", "self_attn.v_proj"),
                 ("attn.out", "self_attn.out_proj"), ("mlp.0", "fc1"),
                 ("mlp.2", "fc2"), ("ln_post", "layer_norm"),
                 ("positional_embedding", "embed_positions.weight")]
        state = {}
        for k, v in openai_whisper.load_model(
                str(HOME / "whisper/base.pt"),
                device="cpu").encoder.state_dict().items():
            for a, b in names:
                k = k.replace(a, b)
            state[k] = v
        m.encoder.load_state_dict(state, strict=True)
        self.model = m.eval().to(device or "cuda")
    we.WhisperEncoder.__init__ = init
    from soulxsinger.models.soulxsinger_svc import SoulXSingerSVC
    m = SoulXSingerSVC(OmegaConf.load(HOME / "soulx/config.yaml"))
    m.load_state_dict(load_pt(HOME / "soulx/model-svc.pt")["state_dict"],
                      strict=True)
    m = m.to(DEV).eval()
    for x in m.modules():
        if hasattr(getattr(x, "config", None), "_attn_implementation"):
            x.config._attn_implementation = "sdpa"
    return m


@torch.inference_mode()
def convert(svc, wav24: np.ndarray, ref: str, notes: list[dict] | None = None,
            tune: float = 0.0, slow: float = 1.0,
            own_words: bool = False) -> np.ndarray:
    """Give a recording the voice of `ref`. With `own_words` it only takes
    over how that voice is coloured (`takes.colour`)."""
    # the model reads pitch at 50 Hz
    voices = known.setdefault("voices", {})
    who = (ref, Path(ref).stat().st_mtime)
    if who not in voices:
        voice = load_reference(ref, 24000)
        voices[who] = voice, pitch(voice, 24000, 20.0)
    f0 = as_sung = pitch(wav24, 24000, 20.0)
    octave = takes.octave_off(f0, 0.02, notes) if notes else 0
    f0 = f0 * 2 ** (octave / 12)
    if notes and (tune or slow > 1):
        # speeding up later would turn vibrato into a bleat
        f0 = takes.tune_f0(f0, 0.02, notes, tune, 0.3 if slow > 1 else 1.0)
    (pw, pf), (gw, gf) = (
        [torch.from_numpy(x.astype(np.float32))[None].to(DEV) for x in pair]
        for pair in (voices[who], (wav24, f0)))
    out, _ = svc.infer(pw, gw, pf, gf, auto_shift=False, pitch_shift=0,
                       n_steps=32, cfg=3, use_fp16=True)
    out = out.squeeze().float().cpu().numpy()
    if own_words and not octave:
        out = takes.colour(takes.bend(wav24, 24000, as_sung, f0, 0.02), out,
                           24000, slow)
    return out


# --- the band ----------------------------------------------------------------

PIECE, EDGE = 500, 25      # latent frames (25 per second) handled at a time


@torch.inference_mode()
def to_latent(vae, stereo: np.ndarray) -> torch.Tensor:
    """Audio at 48 kHz -> latents, a piece at a time: a whole song at once
    does not fit on the card. The pieces overlap, so no seam is left."""
    t, out = stereo.shape[1] // 1920, []
    for a in range(0, t, PIECE):
        lo, hi = max(0, a - EDGE), min(t, a + PIECE + EDGE)
        z = vae.encode(torch.from_numpy(
            stereo[None, :, lo * 1920:hi * 1920]).to(DEV)).latent_dist.mode()
        out.append(z.transpose(1, 2).float()[:, a - lo:a - lo + PIECE].cpu())
    return torch.cat(out, 1)[:, :t]


@torch.inference_mode()
def to_audio(vae, z: torch.Tensor) -> np.ndarray:
    t, out = z.shape[1], []
    for a in range(0, t, PIECE):
        lo, hi = max(0, a - EDGE), min(t, a + PIECE + EDGE)
        w = vae.decode(z[:, lo:hi].to(DEV).transpose(1, 2)).sample.float()[0]
        b = min(a + PIECE, t)
        out.append(w[:, (a - lo) * 1920:(b - lo) * 1920].cpu().numpy())
    return np.concatenate(out, 1)


@torch.inference_mode()
def read_band(jobs: list[dict]):
    import mn5_codec_models as mc
    from transformers import AutoTokenizer
    vae = shelf.take("vae", load_vae)
    tok25, bridge = shelf.take("bridge", load_bridge)
    for j in jobs:
        w, _ = librosa.load(j["band"], sr=48000, mono=False)
        j["guide"] = np.stack([w, w]) if w.ndim == 1 else w
        z = to_latent(vae, j["guide"])
        j["T"] = z.shape[1]
        _, _, ids, _ = tok25.forward_latents(z.to(DEV), stride=1)
        j["src"] = bridge(ids.long(), j["T"]).cpu()
    shelf.back("vae", vae)
    shelf.back("bridge", (tok25, bridge))
    del vae, tok25, bridge
    free()
    stamp("band parts read")
    tk = AutoTokenizer.from_pretrained(ACE, subfolder="tokenizer")
    te, ce = shelf.take("text", load_text)
    null = ce.null_condition_emb.clone().to(BF).cpu()
    silence = ce.silence_latent.clone()
    lyric = tk(["# Languages\nunknown\n\n# Lyric\n[Instrumental]<|endoftext|>"],
               return_tensors="pt").to(DEV)
    for j in jobs:
        meta = (f"- bpm: {int(round(j['bpm']))}\n"
                f"- timesignature: {j['beats']}\n- keyscale: {j['key']}\n"
                f"- duration: {j['T'] // 25} seconds\n")

        def read(instruction: str) -> torch.Tensor:
            text = tk([mc.SFT_GEN_PROMPT.format(instruction, j["words"], meta)],
                      truncation=True, max_length=280,
                      return_tensors="pt").to(DEV)
            hidden, _ = ce(
                text_hidden_states=te(input_ids=text.input_ids)
                .last_hidden_state.float(),
                text_attention_mask=text.attention_mask.bool(),
                lyric_hidden_states=te.get_input_embeddings()(
                    lyric.input_ids).float(),
                lyric_attention_mask=lyric.attention_mask.bool(),
                refer_audio_acoustic_hidden_states_packed=silence[:, :75]
                .float(),
                refer_audio_order_mask=torch.zeros(1, device=DEV,
                                                   dtype=torch.long))
            return hidden.to(BF).cpu()
        j["cond"] = read(mc.COVER_INSTRUCTION)
        if j["follow"] < 1:
            # the stored silence is ten minutes long
            j["free"] = (read(mc.TEXT2MUSIC_INSTRUCTION),
                         silence[:, :j["T"]].float().cpu())
    shelf.back("text", (te, ce))
    del te, ce
    free()
    return null, silence.to(BF).cpu()


def listen_to(guide: np.ndarray, played: np.ndarray) -> dict:
    """Did the band play our song? The same chords, on the same beat: the
    voice has to fit on it."""
    def features(w):
        w = librosa.resample(w.mean(0), orig_sr=48000, target_sr=22050)
        harmonic = librosa.effects.harmonic(w)
        return (librosa.feature.chroma_cqt(y=harmonic, sr=22050,
                                           hop_length=512),
                librosa.onset.onset_strength(y=w, sr=22050, hop_length=512))
    return takes.follows(*features(guide), *features(played))


def play(jobs: list[dict]) -> None:
    say("progress", stage="band", value=0.03)
    null, silence = read_band(jobs)
    Dit.seconds = max(j["T"] for j in jobs) / 25
    todo = list(jobs)
    for r in range(2):                # one more try for what went astray
        dit = shelf.take("dit", load_dit)
        done = []
        for i, j in enumerate(todo):
            base, width = (0.1, 0.65) if r == 0 else (0.8, 0.12)
            done.append((j, sample(
                dit.model, j, null, silence, j["seed"] + 1000 * r,
                tick=lambda x, i=i: say(
                    "progress", stage="band",
                    value=round(base + width * (i + x) / len(todo), 3)))))
        shelf.back("dit", dit)
        del dit
        free()
        vae = shelf.take("vae", load_vae)
        for j, z in done:
            w = to_audio(vae, z)
            verdict = listen_to(j["guide"], w)
            stamp(f"band played: {verdict}")
            if "best" not in j or verdict["score"] > j["best"][0]["score"]:
                j["best"] = verdict, w
        shelf.back("vae", vae)
        del vae
        free()
        say("progress", stage="band", value=0.78)
        todo = [j for j in jobs if not j["best"][0]["good"]]
        if not todo:
            break
    for j in jobs:
        verdict, w = j["best"]
        w = librosa.resample(w, orig_sr=48000, target_sr=44100)
        w = w / max(float(np.abs(w).max()), 1e-6) * 0.9
        part = Path(j["out"]).with_suffix(".part.wav")
        sf.write(part, w.T, 44100, subtype="PCM_24")
        part.replace(j["out"])
        say("done", out=j["out"], band=verdict)
    stamp("done")


# --- the whole render --------------------------------------------------------

def save(path: str | Path, w24: np.ndarray) -> None:
    """Complete files only: the app takes any file it finds as finished."""
    w = librosa.resample(w24, orig_sr=24000, target_sr=44100)
    part = Path(path).with_suffix(".part.wav")
    sf.write(part, w, 44100)
    part.replace(path)


def keep_raw(j: dict, best: list[tuple[dict, np.ndarray]]) -> None:
    """The takes before they got their voice, so that another amount of
    autotune does not need the singing again, and what was heard in them."""
    if not j.get("raw"):
        return
    raw = Path(j["raw"])
    for k, (_, w) in enumerate(best):
        sf.write(takes.version_path(raw, k), w, 24000)
    part = raw.with_suffix(".part.json")
    part.write_text(json.dumps({"gender": j["gender"], "notes": j["notes"],
                                "versions": [v for v, _ in best]}),
                    encoding="utf-8")
    part.replace(raw.with_suffix(".json"))


def give_voice(j: dict, svc, k: int, w: np.ndarray, notes) -> None:
    if svc is not None and j.get("ref"):
        w = convert(svc, w, j["ref"], notes, j.get("tune", 0.0),
                    j.get("slow", 1.0), "octave" in j or "slow" in j)
    # last of all: the voice model does not follow quick words either
    w = takes.faster(w, 24000, j.get("slow", 1.0), j.get("lead", 0.0))
    save(takes.version_path(Path(j["out"]), k), w)


def voice_only(j: dict, svc) -> None:
    """Raw takes that only need a voice: other autotune, or a recording."""
    if "src" in j:
        w, _ = librosa.load(j["src"], sr=24000, mono=True)
        save(j["out"], convert(svc, w, j["ref"]))
        return
    raw = Path(j["raw"])
    info = json.loads(raw.with_suffix(".json").read_text(encoding="utf-8"))
    # what the song uses comes first, and the best of those last: that is the
    # file by which the app knows that the phrase is there
    use = sorted({0, *j.get("picks", [])}, reverse=True)
    for k in range(len(info["versions"])):
        if k not in use:
            later.append((j, k, info["notes"]))
    for k in use:
        if k < len(info["versions"]):
            give_voice(j, svc, k, read_raw(raw, k), info["notes"])


def read_raw(raw: Path, k: int) -> np.ndarray:
    return sf.read(takes.version_path(raw, k), dtype="float32")[0]


def finish_versions(interrupted=lambda: False) -> None:
    """The versions nobody waits for, once the result has been delivered."""
    svc = None
    while later and not interrupted():
        j, k, notes = later.pop(0)
        if takes.version_path(Path(j["out"]), k).exists():
            continue
        svc = svc or shelf.take("svc", load_svc)
        give_voice(j, svc, k, read_raw(Path(j["raw"]), k), notes)
    if svc is not None:
        shelf.back("svc", svc)


def voice_type(j: dict) -> str:
    """A "warm baritone" drops a high melody an octave."""
    high = np.median([n["pitch"] for n in j["notes"]]) >= TENOR
    return "male powerful tenor" if high and j["gender"] == "male" \
        else VOICE[j["gender"]]


def prepare(j: dict) -> None:
    """Place the melody in the singer's own range."""
    if j.get("ref") and not j.get("gender"):
        f0 = pitch(load_reference(j["ref"], 16000), 16000, 10.0)
        f0 = f0[f0 > 0]
        j["gender"] = "female" if len(f0) and np.median(f0) > 165 else "male"
    shift = j["octave"][j["gender"]] if "octave" in j else \
        takes.octave_shift(j["notes"], j["gender"], j.get("spoken", False))
    j["notes"] = [dict(n, pitch=n["pitch"] + shift) for n in j["notes"]]


def run(spec: dict) -> None:
    band = [j for j in spec["jobs"] if "band" in j]
    ready = [j for j in spec["jobs"] if "src" in j or j.get("sung")]
    jobs = [j for j in spec["jobs"] if j not in ready and j not in band]
    if band:
        play(band)
    if jobs:
        sing(jobs, spec)
    if ready:
        svc = shelf.take("svc", load_svc)
        for i, j in enumerate(ready):
            voice_only(j, svc)
            say("done", out=j["out"])
            say("progress", stage="voice", value=round((i + 1) / len(ready), 3))
        shelf.back("svc", svc)


def sing(jobs: list[dict], spec: dict) -> None:
    for j in jobs:
        prepare(j)
        j["all"] = []
    say("progress", stage="prepare", value=0.03)
    null, silence = read_songs(jobs)
    todo, seed, rounds = jobs, spec.get("seed", 1), spec.get("rounds", 2)
    per_round = spec.get("takes", 2)
    for r in range(rounds):
        base, width = (0.10, 0.55) if r == 0 else (0.72, 0.10)
        Dit.seconds = 20.0
        dit = shelf.take("dit", load_dit)
        say("progress", stage="sing", value=base)
        sung = []
        for i, j in enumerate(todo):
            for k in range(per_round):
                # another take starts from other noise, so it sounds different
                # (seed 1 drops nearly every high melody an octave)
                sung.append((j, sample(dit.model, j, null, silence,
                                       seed + k + 1000 * j.get("take", 0)
                                       + ("octave" in j))))
                say("progress", stage="sing",
                    value=round(base + width * len(sung)
                                / (len(todo) * per_round), 3))
        seed += per_round
        shelf.back("dit", dit)
        del dit
        free()
        vae = shelf.take("vae", load_vae)
        audio = []
        with torch.inference_mode():
            for j, z in sung:
                w = vae.decode(z.to(DEV).transpose(1, 2)).sample.float()[0]
                audio.append((j, w.cpu().numpy()))
        shelf.back("vae", vae)
        del vae
        free()
        stamp("takes decoded")
        say("progress", stage="judge", value=round(base + width, 3))
        ears = shelf.take("ears", load_ears)
        stamp("listening")
        for j, w in audio:
            w = w / max(float(np.abs(w).max()), 1e-6) * 0.89
            verdict = judge(ears, w, j)
            j["all"].append((verdict, librosa.resample(
                w.mean(0), orig_sr=48000, target_sr=24000)))
        shelf.back("ears", ears)
        del ears
        free()
        say("progress", stage="judge", value=0.70 if r == 0 else 0.84)
        for j in todo:
            j["all"].sort(key=lambda x: x[0]["penalty"])
        todo = [j for j in jobs if not takes.good_enough(
            *(j["all"][0][0][k] for k in ("wer", "cents", "silent", "dropped",
                                          "extra")))]
        if not todo:
            break

    svc = shelf.take("svc", load_svc) if any(j.get("ref") for j in jobs) else None
    stamp("voice model loaded")
    for i, j in enumerate(jobs):
        # the best first; the others only when they are worth choosing
        best = [x for k, x in enumerate(j["all"])
                if k == 0 or takes.usable(x[0])][:VERSIONS]
        if not j.get("raw"):
            best = best[:1]
        keep_raw(j, best)
        give_voice(j, svc, 0, best[0][1], j["notes"])
        later.extend((j, k, j["notes"]) for k in range(1, len(best)))
        say("done", out=j["out"], gender=j["gender"], verdict=best[0][0],
            tries=len(j["all"]))
        say("progress", stage="voice", value=round(0.86 + 0.14 * (i + 1)
                                                   / len(jobs), 3))
    if svc is not None:
        shelf.back("svc", svc)
    stamp("done")


def one(path: str) -> bool:
    try:
        if not torch.cuda.is_available():
            raise RuntimeError("no NVIDIA graphics card available")
        run(json.loads(Path(path).read_text(encoding="utf-8")))
        if not SERVE:
            finish_versions()
        say("finished", peak_gb=round(torch.cuda.max_memory_allocated() / 1e9, 2))
        return True
    except Exception as e:  # noqa: BLE001 - reported to the backend
        traceback.print_exc()
        stamp("failed")
        # some of these come from the driver, as an ordinary RuntimeError
        if isinstance(e, (torch.cuda.OutOfMemoryError, MemoryError)) \
                or "out of memory" in str(e):
            say("error", code="gpu_memory", message="the graphics card ran "
                "out of memory; close other programs that use it and try "
                "again")
            return False
        say("error", code="failed", message=f"{type(e).__name__}: {e}")
    return False


def serve() -> None:
    lines: queue.Queue = queue.Queue()
    # Libraries look at the standard input while they load, and on Windows
    # that waits until a pending read of it is done: forever. So listen on a
    # copy and give them an empty one.
    jobs = os.fdopen(os.dup(0), encoding="utf-8")
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)

    def listen() -> None:
        for line in jobs:
            lines.put(line.strip())
        lines.put(None)                 # the app closed
    threading.Thread(target=listen, daemon=True).start()
    while True:
        try:
            path = lines.get(timeout=IDLE)
        except queue.Empty:
            return
        # after a failure start clean: half a model may be on the card
        if path is None or not one(path):
            return
        try:
            finish_versions(interrupted=lambda: not lines.empty())
        except Exception:  # noqa: BLE001 - the result itself is there
            traceback.print_exc()
            return
        shelf.tidy()
        stamp("waiting")


if __name__ == "__main__":
    if SERVE:
        serve()
    else:
        sys.exit(0 if one(sys.argv[2]) else 1)
