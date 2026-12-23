// `taken_at` has no time zone. Date reads it as local time, and prints it as local time again.
const month = new Intl.DateTimeFormat('en', { month: 'short', year: 'numeric' })
const longMonth = new Intl.DateTimeFormat('en', { month: 'long', year: 'numeric' })
const dateTime = new Intl.DateTimeFormat('en', { dateStyle: 'medium', timeStyle: 'short' })
const number = new Intl.NumberFormat('en')

export const formatMonth = (time: string) => month.format(new Date(time))
export const formatLongMonth = (time: string) => longMonth.format(new Date(time))
export const formatTime = (time: string) => dateTime.format(new Date(time))
export const formatNumber = (value: number) => number.format(value)
export const plural = (count: number, one: string, many = `${one}s`) =>
  `${formatNumber(count)} ${count === 1 ? one : many}`

export function formatDuration(ms: number): string {
  const seconds = Math.round(ms / 1000)
  const parts = [Math.floor(seconds / 60) % 60, seconds % 60]
  const hours = Math.floor(seconds / 3600)
  if (hours) parts.unshift(hours)
  return parts.map((part, i) => (i ? String(part).padStart(2, '0') : part)).join(':')
}

export function formatBytes(bytes: number): string {
  if (bytes < 1000) return plural(bytes, 'byte')
  const power = Math.min(4, Math.floor(Math.log10(bytes) / 3))
  const value = bytes / 1000 ** power
  return `${value.toFixed(value < 10 ? 1 : 0)} ${['', 'kB', 'MB', 'GB', 'TB'][power]}`
}
