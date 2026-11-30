const DECORATIVE_GLYPHS = /[▸▾·×✕✖✗✘☓⨯❌+−]/gu

export function cleanVoiceLabel(value: string): string {
  return value
    .replace(DECORATIVE_GLYPHS, ' ')
    .replace(/\s*\([a-z0-9_-]{5,}\)\s*/gi, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 200)
}

export function firstVoiceLabel(...values: Array<string | null | undefined>): string {
  for (const value of values) {
    if (!value) continue
    const label = cleanVoiceLabel(value)
    if (label) return label
  }
  return ''
}

export function sameVoiceLabel(left: string, right: string): boolean {
  return cleanVoiceLabel(left).toLocaleLowerCase('ru-RU')
    === cleanVoiceLabel(right).toLocaleLowerCase('ru-RU')
}
