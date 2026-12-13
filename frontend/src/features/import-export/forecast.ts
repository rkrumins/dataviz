/** What an import will do, said in words: the state of its dry run, and its one sentence. */
import type { ImportForecast } from '@/services/importExportApiService'

export type ForecastState =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ready'; result: ImportForecast }

const n = (count: number) => count.toLocaleString()

/** "In UAT · Sales, this adds 12, updates 40 and removes 3. It leaves 512 as they are." */
export function forecastSentence(f: ImportForecast, where: string): string {
  const s = f.summary
  const does = [
    s.new > 0 && `adds ${n(s.new)}`,
    s.updated > 0 && `updates ${n(s.updated)}`,
    s.deleted > 0 && `removes ${n(s.deleted)}`,
  ].filter(Boolean) as string[]
  if (does.length === 0) {
    return s.invalid > 0 ? `In ${where}, nothing changes: every row that applies already matches.`
      : `Everything here already matches ${where}: nothing changes.`
  }
  const list = does.length === 1 ? does[0] : `${does.slice(0, -1).join(', ')} and ${does[does.length - 1]}`
  return `In ${where}, this ${list}.${s.unchanged > 0 ? ` It leaves ${n(s.unchanged)} as they are.` : ''}`
}
