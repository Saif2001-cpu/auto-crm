const inr = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' })
export const currency = value => inr.format(value)
export const localDate = (days = 0) => {
  const date = new Date(Date.now() + (days * 24 * 60 + 330) * 60000)
  return date.toISOString().slice(0, 10)
}
export const branchDate = (days, timeZone) => {
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-GB', {
    timeZone, year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(new Date()).map(part => [part.type, part.value]))
  return new Date(Date.UTC(Number(parts.year), Number(parts.month) - 1, Number(parts.day) + days)).toISOString().slice(0, 10)
}
