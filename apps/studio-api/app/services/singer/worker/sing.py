"""Singing worker: runs in its own Python environment, one process per render.

    python sing.py <models dir> <jobs.json>

1. LAION's MIDI-singing model (ACE-Step 1.5 XL) sings the notes and words,
   coloured by a few seconds of the reference voice; several takes per phrase.
2. Whisper and a pitch tracker judge the takes; the best one stays.
3. SoulX-Singer turns that take into the reference voice itself.

Prints one JSON object per line: {"event": "progress"|"done"|"error", ...}.
All models come from the pinned files in models.json. Nothing is uploaded.
"""
from __future__ import annotations

import gc
import json
import sys
import time
import traceback
from pathlib import Path

HOME = Path(sys.argv[1]).resolve()
sys.path[:0] = [str(Path(__file__).resolve().parents[1]),   # takes.py
                str(HOME / "laion/code"), str(HOME / "tok25/inference_code"),
                str(HOME / "soulx-code")]

import librosa  # noqa: E402
import numpy as np  # noqa: E402
import pyworld  # noqa: E402
import soundfile as sf  # noqa: E402
import takes  # noqa: E402
import torch  # noqa: E402

DEV = torch.device("cuda")
BF = torch.bfloat16
ACE = HOME / "ace"
LANG = {"nl": "Dutch", "en": "English", "de": "German", "fr": "French"}
VOICE = {"male": "male warm baritone", "female": "female lyric soprano"}
STEPS = 25          # more steps were not audibly better in the listening test
STARTED = time.time()
TAIL = 0.8          # seconds of silence kept after the last note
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
          f"{left:.1f} GB free)", file=sys.stderr, flush=True)


def load_pt(path: Path):
    return torch.load(path, map_location="cpu", weights_only=True, mmap=True)


def free() -> None:
    gc.collect()
    torch.cuda.empty_cache()
    # torch also keeps the RAM that streamed blocks used (4 GB); give it back
    if hasattr(torch._C, "_host_emptyCache"):
        torch._C._host_emptyCache()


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


@torch.inference_mode()
def encode(jobs: list[dict]):
    import midi_dsp_synth as synth
    import mn5_codec_models as mc
    from diffusers.pipelines.ace_step.modeling_ace_step import \
        AceStepConditionEncoder
    from transformers import AutoModel, AutoTokenizer

    vae = load_vae()
    tok25, bridge = load_bridge()
    refs: dict[str, torch.Tensor] = {}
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
    del vae, tok25, bridge
    free()

    stamp("melodies read")
    tk = AutoTokenizer.from_pretrained(ACE, subfolder="tokenizer")
    te = AutoModel.from_pretrained(
        ACE, subfolder="text_encoder", torch_dtype=BF).to(DEV).eval()
    ce = AceStepConditionEncoder.from_config(
        AceStepConditionEncoder.load_config(ACE, subfolder="condition_encoder"))
    ce.load_state_dict({k: v.float() for k, v in
                        load_pt(HOME / "laion/cond_enc_bf16.pt").items()},
                       strict=True)
    ce = ce.to(DEV, torch.float32).eval()
    stamp("text models loaded")
    null = ce.null_condition_emb.clone().to(BF).cpu()
    silence = ce.silence_latent.clone()
    for j in jobs:
        key = synth.analyze_midi_notes(j["notes"], j["gender"])["keyscale"]
        caption = (
            "Dry close-mic studio solo a cappella singing voice, "
            f"{VOICE[j['gender']]}, {LANG[j['lang']]} vocal performance, clear "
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
    del te, ce
    free()
    return null, silence


def load_dit():
    """The 8 GB model. Blocks that do not fit on the card stay in RAM and
    visit it one at a time, so an 8 GB card is enough."""
    from accelerate import init_empty_weights
    from diffusers import AceStepTransformer1DModel
    cfg = AceStepTransformer1DModel.load_config(ACE, subfolder="transformer")
    with init_empty_weights():
        m = AceStepTransformer1DModel.from_config(cfg)
    m.load_state_dict({k: v.to(BF) for k, v in
                       load_pt(HOME / "laion/dit_full_bf16.pt").items()},
                      strict=True, assign=True)
    m.eval()
    blocks = next(v for v in m.children()
                  if isinstance(v, torch.nn.ModuleList) and len(v) == 32)
    for c in m.children():
        if c is not blocks:
            c.to(DEV)
    for p in m.parameters(recurse=False):
        p.data = p.data.to(DEV)
    size = sum(p.numel() * p.element_size() for p in blocks[0].parameters())
    # Leave working memory free. When the card is full Windows quietly moves
    # data to system memory, and everything takes several times as long.
    room = torch.cuda.mem_get_info()[0] - 2.3e9
    resident = int(np.clip(room // size, 0, 32))
    for i, b in enumerate(blocks):
        if i < resident:
            b.to(DEV)
            continue
        home = [(p, p.data.pin_memory()) for p in b.parameters()]
        for p, h in home:
            p.data = h

        def enter(mod, args, home=home):
            for p, h in home:
                p.data = h.to(DEV, non_blocking=True)

        def leave(mod, args, out, home=home):
            for p, h in home:
                p.data = h
        b.register_forward_pre_hook(enter)
        b.register_forward_hook(leave)
    for name, buf in list(m.named_buffers()):
        if buf.device.type != "cuda":
            owner, _, leaf = name.rpartition(".")
            setattr(m.get_submodule(owner), leaf, buf.to(DEV))
    free()
    stamp(f"singing model loaded, {resident} of 32 blocks on the card")
    return m


@torch.inference_mode()
def sample(dit, j: dict, null, silence, seed: int) -> torch.Tensor:
    from diffusers.guiders.adaptive_projected_guidance import (
        MomentumBuffer, normalized_guidance)
    t, cond, src = j["T"], j["cond"].to(DEV), j["src"].to(DEV, BF)
    context = torch.cat([src, torch.ones_like(src)], -1)
    enc = torch.cat([cond, null.to(DEV).expand(1, cond.shape[1], -1)])
    x = torch.randn((1, t, 64), device=DEV,
                    generator=torch.Generator(DEV).manual_seed(seed)).to(BF)
    line = torch.linspace(1, 0, STEPS + 1, device=DEV)
    sigma = 3.0 * line / (1 + 2.0 * line)
    momentum = MomentumBuffer(momentum=-0.75)
    for i in range(STEPS):
        a, b = float(sigma[i]), float(sigma[i + 1])
        tt = torch.tensor([a, a], device=DEV, dtype=BF)
        with torch.autocast("cuda", dtype=BF):
            out = dit(hidden_states=torch.cat([x, x]), timestep=tt,
                      timestep_r=tt, encoder_hidden_states=enc,
                      context_latents=torch.cat([context, context]),
                      return_dict=False)[0]
        good, blank = out.chunk(2)
        v = normalized_guidance(
            pred_cond=good.float(), pred_uncond=blank.float(),
            guidance_scale=4.5, momentum_buffer=momentum, eta=0.0,
            norm_threshold=2.5, use_original_formulation=True, norm_dim=(1,))
        x = (x.float() + (b - a) * v.float()).to(BF)
    return x.float().cpu()


# --- step 2: judging ---------------------------------------------------------

def pitch(w: np.ndarray, sr: int, period_ms: float) -> np.ndarray:
    f0, _ = pyworld.harvest(w.astype(np.float64), sr, f0_floor=60,
                            f0_ceil=1100, frame_period=period_ms)
    return f0.astype(np.float32)


def judge(whisper_model, wav48: np.ndarray, j: dict) -> dict:
    w = librosa.resample(wav48.mean(0), orig_sr=48000, target_sr=16000)
    heard = whisper_model.transcribe(
        w.astype(np.float32), language=j["lang"], temperature=0,
        condition_on_previous_text=False)["text"].strip()
    rms = librosa.feature.rms(y=w, frame_length=640, hop_length=160)[0]
    level = 20 * np.log10(rms / max(np.percentile(rms, 95), 1e-6) + 1e-6)
    wer, dropped = takes.compare_words(" ".join(j["lyrics"]), heard)
    cents = takes.pitch_error_cents(pitch(w, 16000, 10.0), j["notes"])
    silent = takes.silent_share(level, j["notes"])
    return {"wer": round(wer, 3), "cents": round(cents, 1),
            "silent": round(silent, 3), "heard": heard,
            "dropped": dropped,
            "penalty": round(takes.penalty(wer, cents, silent), 1)}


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
def convert(svc, wav24: np.ndarray, ref: str) -> np.ndarray:
    voice = load_reference(ref, 24000)

    def tensors(w):
        f0 = pitch(w, 24000, 20.0)          # the model reads pitch at 50 Hz
        return (torch.from_numpy(w.astype(np.float32))[None].to(DEV),
                torch.from_numpy(f0)[None].to(DEV))
    (pw, pf), (gw, gf) = tensors(voice), tensors(wav24)
    out, _ = svc.infer(pw, gw, pf, gf, auto_shift=False, pitch_shift=0,
                       n_steps=32, cfg=3, use_fp16=True)
    return out.squeeze().float().cpu().numpy()


# --- the whole render --------------------------------------------------------

def save(path: str, w24: np.ndarray) -> None:
    """Complete files only: the app takes any file it finds as finished."""
    w = librosa.resample(w24, orig_sr=24000, target_sr=44100)
    part = Path(path).with_suffix(".part.wav")
    sf.write(part, w, 44100)
    part.replace(path)


def prepare(j: dict) -> None:
    """Place the melody in the singer's own range."""
    if j.get("ref") and not j.get("gender"):
        f0 = pitch(load_reference(j["ref"], 16000), 16000, 10.0)
        f0 = f0[f0 > 0]
        j["gender"] = "female" if len(f0) and np.median(f0) > 165 else "male"
    shift = takes.octave_shift(j["notes"], j["gender"])
    j["notes"] = [dict(n, pitch=n["pitch"] + shift) for n in j["notes"]]


def run(spec: dict) -> None:
    if "src" in spec["jobs"][0]:      # a recorded take: only the voice changes
        svc = load_svc()
        for j in spec["jobs"]:
            w, _ = librosa.load(j["src"], sr=24000, mono=True)
            save(j["out"], convert(svc, w, j["ref"]))
            say("done", out=j["out"])
        return
    import whisper
    jobs = spec["jobs"]
    for j in jobs:
        prepare(j)
        j["best"] = None
    say("progress", stage="prepare", value=0.03)
    null, silence = encode(jobs)
    todo, seed, rounds = jobs, spec.get("seed", 1), spec.get("rounds", 2)
    per_round = spec.get("takes", 2)
    for r in range(rounds):
        base, width = (0.10, 0.55) if r == 0 else (0.72, 0.10)
        dit = load_dit()
        say("progress", stage="sing", value=base)
        sung = []
        for i, j in enumerate(todo):
            for k in range(per_round):
                # another take starts from other noise, so it sounds different
                sung.append((j, sample(dit, j, null, silence,
                                       seed + k + 1000 * j.get("take", 0))))
                say("progress", stage="sing",
                    value=round(base + width * len(sung)
                                / (len(todo) * per_round), 3))
        seed += per_round
        del dit
        free()
        vae = load_vae()
        audio = []
        with torch.inference_mode():
            for j, z in sung:
                w = vae.decode(z.to(DEV).transpose(1, 2)).sample.float()[0]
                audio.append((j, w.cpu().numpy()))
        del vae
        free()
        stamp("takes decoded")
        ears = whisper.load_model(str(HOME / "whisper/large-v3-turbo.pt"),
                                  device="cuda")
        stamp("listening")
        for j, w in audio:
            w = w / max(float(np.abs(w).max()), 1e-6) * 0.89
            verdict = judge(ears, w, j)
            j.setdefault("verdicts", []).append(verdict)
            if j["best"] is None or verdict["penalty"] < j["best"][0]["penalty"]:
                j["best"] = (verdict, w)
        del ears
        free()
        say("progress", stage="judge", value=0.70 if r == 0 else 0.84)
        todo = [j for j in jobs if not takes.good_enough(
            *(j["best"][0][k] for k in ("wer", "cents", "silent", "dropped")))]
        if not todo:
            break

    svc = load_svc() if any(j.get("ref") for j in jobs) else None
    stamp("voice model loaded")
    for i, j in enumerate(jobs):
        verdict, w = j["best"]
        w = librosa.resample(w.mean(0), orig_sr=48000, target_sr=24000)
        stamp("converting")
        if svc is not None and j.get("ref"):
            w = convert(svc, w, j["ref"])
        save(j["out"], w)
        say("done", out=j["out"], gender=j["gender"], verdict=verdict,
            tries=len(j["verdicts"]))
        say("progress", stage="voice", value=round(0.86 + 0.14 * (i + 1)
                                                   / len(jobs), 3))


if __name__ == "__main__":
    try:
        if not torch.cuda.is_available():
            raise RuntimeError("no NVIDIA graphics card available")
        run(json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")))
        say("finished", peak_gb=round(torch.cuda.max_memory_allocated() / 1e9, 2))
    except torch.cuda.OutOfMemoryError:
        traceback.print_exc()
        say("error", code="gpu_memory", message="the graphics card ran out of "
            "memory; close other programs that use it and try again")
        sys.exit(1)
    except Exception as e:  # noqa: BLE001 — reported to the backend
        traceback.print_exc()
        say("error", code="failed", message=f"{type(e).__name__}: {e}")
        sys.exit(1)
