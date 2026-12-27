/** One line of /voice/recordings. */
export interface Recording {
  id: string; filename: string; created_at: string | null
  seconds: number | null; used_by: string[]
}
/** Names the studio made up itself say nothing; the moment does. A file you
 *  brought keeps its own name, without the date the studio put behind it. */
export function recordingName(r: Recording, locale: string): string {
  const own = r.filename.replace(/\.[^.]+$/, '').replace(/_\d{8}-\d{6}$/, '')
  const made = /^(wizard-|consent-|range-|live-recording)/.test(own)
  if (!made || !r.created_at) return own.replace(/_/g, ' ')
  return new Date(r.created_at).toLocaleString(locale, {
    day: 'numeric', month: 'long', year: 'numeric', hour: '2-digit', minute: '2-digit' })
}
export const clock = (s: number) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, '0')}`
