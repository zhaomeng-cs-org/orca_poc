/** Common shape handed to the self-drawn SVG charts. */
export interface ChartPoint {
  /** Full label; the chart may visually truncate it but keeps it in <title>. */
  label: string
  /** null means "no value" (rendered as a gap / skipped slice). */
  value: number | null
}
