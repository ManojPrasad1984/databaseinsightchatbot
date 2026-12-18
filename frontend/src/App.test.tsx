// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { App } from './App'

const sources = [
  { id: 'source-a', name: 'Orders database', database_type: 'postgresql', is_active: true },
  { id: 'source-b', name: 'Products database', database_type: 'mysql', is_active: true },
]

function schemaFor(name: string) {
  return {
    schema_hash: `hash-${name}`,
    schema: {
      relations: [{ name, schema: 'public', kind: 'table', columns: [] }],
    },
  }
}

function mockResponse(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => JSON.stringify(body),
  }
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('tenant workspace source transitions', () => {
  it('allows general AI chat without a data source', async () => {
    let submitted: Record<string, unknown> | null = null
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), 'http://localhost').pathname
      if (path === '/api/v1/queries/history') return mockResponse({ items: [] })
      if (path === '/api/v1/data-sources') return mockResponse({ items: [], can_manage: false })
      if (path === '/api/v1/queries') {
        submitted = JSON.parse(String(init?.body)) as Record<string, unknown>
        return mockResponse({
          query_id: 'chat-1', schema_snapshot_id: null, status: 'answered',
          message: 'I am Database Insight AI.', ai_tokens_used: 12,
          generated_sql: null, data: null,
        })
      }
      throw new Error(`Unexpected request: ${path}`)
    }) as unknown as typeof fetch)

    const user = userEvent.setup()
    render(<App auth={{ mode: 'entra', identity: 'analyst@example.test', getHeaders: async () => ({}) }} />)
    await user.type(screen.getByRole('textbox', { name: 'Question' }), 'Hi, what is your name?')
    await user.click(screen.getByRole('button', { name: 'Ask' }))

    expect(await screen.findByText('AI answer')).toBeTruthy()
    expect(screen.getByText('I am Database Insight AI.')).toBeTruthy()
    expect(submitted).toMatchObject({ data_source_id: null, question: 'Hi, what is your name?' })
  })

  it('clears the question box after asking and shows server suggestions', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const path = new URL(String(input), 'http://localhost').pathname
      if (path === '/api/v1/queries/history') return mockResponse({ items: [] })
      if (path === '/api/v1/data-sources') return mockResponse({ items: [], can_manage: false })
      if (path === '/api/v1/queries') {
        return mockResponse({
          query_id: 'q-1', schema_snapshot_id: null, status: 'clarification',
          message: 'The discovered schema does not contain enough information to answer the question.',
          ai_tokens_used: 5, generated_sql: null, data: null,
          suggestions: ['Show total LineTotal by month from Sales.SalesOrderDetail using ModifiedDate'],
        })
      }
      throw new Error(`Unexpected request: ${path}`)
    }) as unknown as typeof fetch)

    const user = userEvent.setup()
    render(<App auth={{ mode: 'entra', identity: 'analyst@example.test', getHeaders: async () => ({}) }} />)
    const box = screen.getByRole('textbox', { name: 'Question' }) as HTMLTextAreaElement
    await user.type(box, 'Top products by margin')
    await user.click(screen.getByRole('button', { name: 'Ask' }))

    expect(await screen.findByText('CLOSEST QUESTIONS I CAN ANSWER')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Show total LineTotal by month from Sales.SalesOrderDetail using ModifiedDate' })).toBeTruthy()
    expect(box.value).toBe('')
  })

  it('restores the question when the request fails', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const path = new URL(String(input), 'http://localhost').pathname
      if (path === '/api/v1/queries/history') return mockResponse({ items: [] })
      if (path === '/api/v1/data-sources') return mockResponse({ items: [], can_manage: false })
      if (path === '/api/v1/queries') return mockResponse({ detail: 'Service unavailable' }, 503)
      throw new Error(`Unexpected request: ${path}`)
    }) as unknown as typeof fetch)

    const user = userEvent.setup()
    render(<App auth={{ mode: 'entra', identity: 'analyst@example.test', getHeaders: async () => ({}) }} />)
    const box = screen.getByRole('textbox', { name: 'Question' }) as HTMLTextAreaElement
    await user.type(box, 'Total sales by year')
    await user.click(screen.getByRole('button', { name: 'Ask' }))

    await waitFor(() => expect(box.value).toBe('Total sales by year'))
  })

  it('does not show a previous source schema or result after switching sources', async () => {
    const calls: Array<{ path: string; init?: RequestInit }> = []
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), 'http://localhost').pathname
      calls.push({ path, init })
      if (path === '/api/v1/data-sources') {
        return mockResponse({ items: sources, can_manage: false })
      }
      if (path === '/api/v1/queries/history') return mockResponse({ items: [] })
      if (path === '/api/v1/data-sources/source-a/schema') return mockResponse(schemaFor('orders'))
      if (path === '/api/v1/data-sources/source-b/schema') return mockResponse(schemaFor('products'))
      if (path === '/api/v1/queries') {
        return mockResponse({
          query_id: 'query-a',
          schema_snapshot_id: 'snapshot-a',
          status: 'completed',
          message: 'Returned 1 row.',
          generated_sql: 'SELECT id FROM orders LIMIT 1001',
          data: { columns: ['id'], rows: [{ id: 42 }], row_count: 1, truncated: false },
        })
      }
      throw new Error(`Unexpected request: ${path}`)
    }) as unknown as typeof fetch)

    const user = userEvent.setup()
    render(<App auth={{ mode: 'entra', identity: 'analyst@example.test', getHeaders: async () => ({}) }} />)

    await screen.findByText('orders')
    const sourcePicker = screen.getByRole('combobox')
    await user.type(screen.getByRole('textbox', { name: 'Question' }), 'List order ids')
    await user.click(screen.getByRole('button', { name: 'Ask' }))
    await screen.findByText('Query complete')
    expect(screen.getByText('42')).toBeTruthy()

    await user.selectOptions(sourcePicker, 'source-b')

    await waitFor(() => expect(screen.queryByText('Query complete')).toBeNull())
    expect(screen.queryByText('42')).toBeNull()
    expect(screen.queryByText('orders')).toBeNull()
    await screen.findByText('products')
    expect(calls.some((call) => call.path === '/api/v1/data-sources/source-b/schema')).toBe(true)
  })

  it('shows source management only when the tenant API grants it', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) =>
      new URL(String(input), 'http://localhost').pathname === '/api/v1/queries/history'
        ? mockResponse({ items: [] })
        : mockResponse({ items: [], can_manage: true })
    ) as unknown as typeof fetch)
    render(<App auth={{ mode: 'entra', identity: 'admin@example.test', getHeaders: async () => ({}) }} />)

    await screen.findByRole('button', { name: 'Add data source' })
    await userEvent.setup().click(screen.getByRole('button', { name: 'Add data source' }))
    expect(screen.getByRole('dialog', { name: 'Connect a data source' })).toBeTruthy()
    expect(screen.getByText('Password environment variable')).toBeTruthy()
  })

  it('rejects a pasted password before sending a data source request', async () => {
    const calls: Array<{ path: string; method?: string }> = []
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), 'http://localhost').pathname
      calls.push({ path, method: init?.method })
      return path.endsWith('/queries/history')
        ? mockResponse({ items: [] })
        : mockResponse({ items: [], can_manage: true })
    }) as unknown as typeof fetch)
    render(<App auth={{ mode: 'entra', identity: 'admin@example.test', getHeaders: async () => ({}) }} />)

    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Add data source' }))
    await user.type(screen.getByLabelText('Display name'), 'Local warehouse')
    await user.type(screen.getByLabelText('Host'), 'db.example.test')
    await user.type(screen.getByLabelText('Database or service name'), 'warehouse')
    await user.type(screen.getByLabelText('Read-only username'), 'reader')
    await user.type(screen.getByPlaceholderText('WAREHOUSE_PASSWORD'), 'sample-password-value')
    fireEvent.submit(screen.getByRole('dialog').querySelector('form')!)

    const alerts = screen.getAllByRole('alert')
    expect(alerts.some((alert) => alert.textContent?.includes('Do not paste the database password'))).toBe(true)
    expect(calls.some((call) => call.path === '/api/v1/data-sources' && call.method === 'POST')).toBe(false)
  })

  it('lets tenant admins disable and reactivate a data source', async () => {
    const managedSources = [{ ...sources[0] }]
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), 'http://localhost').pathname
      if (path === '/api/v1/data-sources' && !init?.method) {
        return mockResponse({ items: managedSources, can_manage: true })
      }
      if (path === '/api/v1/queries/history') return mockResponse({ items: [] })
      if (path === '/api/v1/data-sources/source-a/schema') return mockResponse(schemaFor('orders'))
      if (path === '/api/v1/data-sources/source-a' && init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body)) as { is_active: boolean }
        managedSources[0].is_active = body.is_active
        return mockResponse({ ...managedSources[0] })
      }
      throw new Error(`Unexpected request: ${path}`)
    }) as unknown as typeof fetch)

    const user = userEvent.setup()
    render(<App auth={{ mode: 'entra', identity: 'admin@example.test', getHeaders: async () => ({}) }} />)

    await screen.findByText('orders')
    await user.click(screen.getByRole('button', { name: 'Disable' }))
    await screen.findByRole('button', { name: 'Reactivate' })
    expect(screen.queryByRole('option', { name: 'Orders database' })).toBeNull()

    await user.click(screen.getByRole('button', { name: 'Reactivate' }))
    await screen.findByRole('option', { name: 'Orders database' })
    expect(screen.getByRole('button', { name: 'Disable' })).toBeTruthy()
  })

  it('shows the signed-in user recent questions and restores one to the composer', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const path = new URL(String(input), 'http://localhost').pathname
      if (path === '/api/v1/data-sources') return mockResponse({ items: sources, can_manage: false })
      if (path.endsWith('/schema')) return mockResponse(schemaFor('orders'))
      if (path === '/api/v1/queries/history') return mockResponse({ items: [{
        query_id: 'history-1', data_source_id: 'source-a', question: 'Count orders',
        status: 'completed', created_at: '2026-12-17T00:00:00Z',
      }] })
      throw new Error(`Unexpected request: ${path}`)
    }) as unknown as typeof fetch)

    render(<App auth={{ mode: 'entra', identity: 'analyst@example.test', getHeaders: async () => ({}) }} />)
    const previousQuestion = await screen.findByRole('button', { name: /Count orders/ })
    await userEvent.setup().click(previousQuestion)
    expect((screen.getByRole('textbox', { name: 'Question' }) as HTMLTextAreaElement).value).toBe('Count orders')
  })

  it('offers schema-aware questions after the schema cannot answer', async () => {
    let submitted: Record<string, unknown> | null = null
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), 'http://localhost').pathname
      if (path === '/api/v1/data-sources') return mockResponse({ items: [sources[0]], can_manage: false })
      if (path === '/api/v1/queries/history') return mockResponse({ items: [] })
      if (path.endsWith('/schema')) return mockResponse({
        schema_hash: 'people-schema',
        schema: { relations: [{ name: 'Person', schema: 'Person', kind: 'table', columns: [
          { name: 'FirstName', data_type: 'nvarchar', nullable: false },
          { name: 'LastName', data_type: 'nvarchar', nullable: false },
        ] }] },
      })
      if (path === '/api/v1/queries') {
        submitted = JSON.parse(String(init?.body)) as Record<string, unknown>
        return mockResponse({ query_id: 'clarify-1', schema_snapshot_id: null, status: 'clarification',
          message: 'The discovered schema does not contain enough information to answer the question.',
          ai_tokens_used: null, generated_sql: null, data: null })
      }
      throw new Error(`Unexpected request: ${path}`)
    }) as unknown as typeof fetch)

    const user = userEvent.setup()
    render(<App auth={{ mode: 'entra', identity: 'analyst@example.test', getHeaders: async () => ({}) }} />)
    await user.type(screen.getByRole('textbox', { name: 'Question' }), 'Give list of person')
    await user.click(screen.getByRole('button', { name: 'Ask' }))
    await screen.findByText('More context needed')
    const suggestion = await screen.findByRole('button', { name: 'Show 10 people with first and last names' })
    expect(screen.getByRole('button', { name: 'How many people are in the database?' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Show 10 addresses with city and postal code' })).toBeNull()
    await user.click(suggestion)

    expect(submitted).toMatchObject({ question: 'Show 10 people with first and last names' })
  })

  it('lets tenant admins refresh stored schema metadata', async () => {
    const calls: Array<{ path: string; method?: string }> = []
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), 'http://localhost').pathname
      calls.push({ path, method: init?.method })
      if (path === '/api/v1/data-sources') return mockResponse({ items: [sources[0]], can_manage: true })
      if (path === '/api/v1/queries/history') return mockResponse({ items: [] })
      if (path.endsWith('/schema')) return mockResponse({
        schema_hash: 'fresh-people-schema',
        schema: { relations: [{ name: 'Person', schema: 'Person', kind: 'table', columns: [
          { name: 'FirstName', data_type: 'nvarchar', nullable: false },
          { name: 'LastName', data_type: 'nvarchar', nullable: false },
        ] }] },
      })
      if (path.endsWith('/schema/refresh') && init?.method === 'POST') return mockResponse({
        data_source_id: sources[0].id, snapshot_id: 'snapshot-new', schema_hash: 'fresh-people-schema',
        schema: { relations: [{ name: 'Person', schema: 'Person', kind: 'table', columns: [
          { name: 'FirstName', data_type: 'nvarchar', nullable: false },
          { name: 'LastName', data_type: 'nvarchar', nullable: false },
        ] }] },
      })
      throw new Error(`Unexpected request: ${path}`)
    }) as unknown as typeof fetch)

    const user = userEvent.setup()
    render(<App auth={{ mode: 'entra', identity: 'admin@example.test', getHeaders: async () => ({}) }} />)
    await screen.findByText('Person')
    await user.click(screen.getByRole('button', { name: 'Refresh schema metadata' }))
    expect((await screen.findByRole('status')).textContent).toContain('Schema refreshed: 1 tables and views found.')
    expect(calls.some((call) => call.path.endsWith('/schema/refresh') && call.method === 'POST')).toBe(true)
  })
})
