/** Tiny ANSI helper with a plain-text fallback. */

export function colorsEnabled(stream: { isTTY?: boolean } = process.stdout): boolean {
  if (process.env.NO_COLOR) return false;
  if (process.env.AGENT_PAY_GUARD_PLAIN) return false;
  return !!stream.isTTY;
}

export class Term {
  color: boolean;
  constructor(color?: boolean | null) {
    this.color = color === null || color === undefined ? colorsEnabled() : color;
  }
  private paint(code: string, text: string): string {
    return this.color ? `\u001b[${code}m${text}\u001b[0m` : text;
  }
  bold = (t: string) => this.paint("1", t);
  dim = (t: string) => this.paint("2", t);
  red = (t: string) => this.paint("31", t);
  green = (t: string) => this.paint("32", t);
  yellow = (t: string) => this.paint("33", t);
  blue = (t: string) => this.paint("34", t);
  magenta = (t: string) => this.paint("35", t);
  cyan = (t: string) => this.paint("36", t);
  white = (t: string) => this.paint("37", t);
}
