import { describe, expect, it } from 'vitest'
import { createPdfReport, reportFilename } from './report'

describe('PDF report generation', () => {
  it('creates a valid multi-column report with query details and result rows', async () => {
    const pdf = await createPdfReport({
      question: 'Revenue by region? / 2026',
      sourceName: 'Sales warehouse',
      databaseType: 'postgresql',
      status: 'completed',
      message: 'Returned 2 rows.',
      generatedSql: 'SELECT region, revenue FROM sales ORDER BY revenue DESC LIMIT 501',
      schemaSnapshotId: 'snapshot-123',
      data: {
        columns: ['region', 'revenue', 'orders', 'year', 'quarter', 'currency'],
        rows: [
          { region: 'North', revenue: 125000, orders: 40, year: 2026, quarter: 1, currency: 'USD' },
          { region: 'South', revenue: 98000, orders: 32, year: 2026, quarter: 1, currency: 'USD' },
        ],
        row_count: 2,
        truncated: false,
      },
    })

    const bytes = new Uint8Array(pdf.output('arraybuffer'))
    expect(new TextDecoder().decode(bytes.slice(0, 5))).toBe('%PDF-')
    expect(bytes.byteLength).toBeGreaterThan(1000)
  })

  it('sanitizes the question for a portable report filename', () => {
    expect(reportFilename('Revenue by region? / 2026', new Date('2026-12-07T00:00:00Z')))
      .toBe('database-insight-revenue-by-region-2026-2026-12-07.pdf')
  })
})
