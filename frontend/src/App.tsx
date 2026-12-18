import { lazy, Suspense, useCallback, useEffect, useMemo, useState } from 'react'
import type { FormEvent, KeyboardEvent } from 'react'
import {
  Activity, ArrowUpRight, Braces, Check, ChevronDown, CircleHelp, Database,
  Download, FileCode2, FileDown, Layers3, LoaderCircle, LockKeyhole, LogIn, LogOut,
  MessageSquareText, Play, Plus, RefreshCw, Search, ShieldCheck, Sparkles, Table2, X,
} from 'lucide-react'
import { downloadPdfReport } from './report'
import './App.css'

const QueryChart = lazy(() => import('./QueryChart'))

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '/api/v1'
const APP_ENVIRONMENT = import.meta.env.VITE_APP_ENV ?? 'local'
const ENVIRONMENT_LABELS: Record<string, string> = {
  local: 'Local', demo: 'Demo', staging: 'Stage', uat: 'UAT', production: 'Production',
}

type DataSource = { id: string; name: string; database_type: string; is_active: boolean }
type SchemaColumn = { name: string; data_type: string; nullable: boolean }
type Relation = { name: string; schema: string | null; kind: string; columns: SchemaColumn[] }
type Row = Record<string, unknown>
type QueryData = { columns: string[]; rows: Row[]; row_count: number; truncated: boolean }
type QueryHistoryItem = {
  query_id: string
  data_source_id: string | null
  question: string | null
  status: string
  ai_tokens_used?: number | null
  created_at: string
}
type QueryResponse = {
  query_id: string
  schema_snapshot_id: string | null
  status: 'completed' | 'answered' | 'clarification' | 'rejected' | 'error' | 'budget_exceeded'
  message: string
  ai_tokens_used: number | null
  generated_sql: string | null
  data: QueryData | null
  suggestions?: string[]
}
type SchemaResponse = { schema_hash: string; schema: { relations: Relation[] } }
type AuthSession = {
  mode: 'development' | 'entra'
  identity: string | null
  getHeaders: () => Promise<Record<string, string>>
  signIn?: () => Promise<void>
  signOut?: () => Promise<void>
  setDevelopmentIdentity?: (identity: string) => void
}

function errorMessage(payload: unknown, status: number) {
  if (typeof payload === 'object' && payload !== null && 'detail' in payload) {
    const detail = (payload as { detail?: unknown }).detail
    if (typeof detail === 'string') return detail
  }
  return `Request failed (${status}).`
}

function displayValue(value: unknown) {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

function quoteCsv(value: unknown) {
  const raw = displayValue(value)
  const text = typeof value === 'string' && /^\s*[=+\-@]/.test(raw) ? `'${raw}` : raw
  return `"${text.replaceAll('"', '""')}"`
}

function downloadCsv(data: QueryData) {
  const content = [
    data.columns.map(quoteCsv).join(','),
    ...data.rows.map((row) => data.columns.map((column) => quoteCsv(row[column])).join(',')),
  ].join('\r\n')
  const url = URL.createObjectURL(new Blob([content], { type: 'text/csv;charset=utf-8' }))
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `database-insight-${new Date().toISOString().slice(0, 10)}.csv`
  anchor.click()
  URL.revokeObjectURL(url)
}

function getChartData(data: QueryData | null) {
  if (!data || data.rows.length < 2 || data.columns.length < 2) return null
  const labelKey = data.columns.find((column) => data.rows.some((row) => typeof row[column] === 'string'))
  const valueKey = data.columns.find((column) => data.rows.some((row) => typeof row[column] === 'number'))
  if (!labelKey || !valueKey) return null
  return {
    labelKey,
    valueKey,
    rows: data.rows
      .filter((row) => typeof row[valueKey] === 'number')
      .map((row) => ({ name: displayValue(row[labelKey]), value: row[valueKey] as number })),
  }
}

function getRetrySuggestions(relations: Relation[]) {
  const allText = relations.map((relation) => `${relation.schema ?? ''}.${relation.name} ${relation.columns.map((column) => column.name).join(' ')}`).join(' ').toLowerCase()
  const suggestions: string[] = []
  const hasPeople = relations.some((relation) => /person/i.test(relation.name))
  if (hasPeople) {
    const person = relations.find((relation) => /person/i.test(relation.name) && relation.columns.some((column) => /firstname/i.test(column.name)))
    if (person) suggestions.push('Show 10 people with first and last names')
    if (relations.some((relation) => /employee/i.test(relation.name))) suggestions.push('Show 10 employees with their names')
    suggestions.push('How many people are in the database?')
  } else {
    if (/\baddress\b/.test(allText)) suggestions.push('Show 10 addresses with city and postal code')
    if (/\bproduct\b/.test(allText)) suggestions.push('Show 10 products with their names and prices')
  }
  if (!suggestions.length) suggestions.push('How many rows are in each table?', 'Show 10 recent records')
  return [...new Set(suggestions)].slice(0, 3)
}

export function App({ auth }: { auth: AuthSession }) {
  const [devUserId, setDevUserId] = useState(() =>
    auth.mode === 'development' ? window.sessionStorage.getItem('database-insight-dev-user') ?? '' : '',
  )
  const [savedUserId, setSavedUserId] = useState(devUserId)
  const [sources, setSources] = useState<DataSource[]>([])
  const [queryHistoryState, setQueryHistoryState] = useState<{ identity: string; items: QueryHistoryItem[] } | null>(null)
  const [canManageSources, setCanManageSources] = useState(false)
  const [selectedSource, setSelectedSource] = useState('')
  const [showSourceForm, setShowSourceForm] = useState(false)
  const [sourceForm, setSourceForm] = useState({
    name: '', database_type: 'postgresql', host: '', port: '', database_name: '',
    username: '', password_reference: '', ssl_mode: 'require',
  })
  const [schemaState, setSchemaState] = useState<{
    sourceId: string
    relations: Relation[]
    schemaHash: string
  } | null>(null)
  const [question, setQuestion] = useState('')
  const [queryState, setQueryState] = useState<{
    sourceId: string
    question: string
    response: QueryResponse
  } | null>(null)
  const [showSql, setShowSql] = useState(true)
  const [busy, setBusy] = useState(false)
  const [registeringSource, setRegisteringSource] = useState(false)
  const [sourceListSettledKey, setSourceListSettledKey] = useState('')
  const [schemaSettledKey, setSchemaSettledKey] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [refreshCounter, setRefreshCounter] = useState(0)
  const [historyRefreshCounter, setHistoryRefreshCounter] = useState(0)

  const identity = auth.mode === 'development' ? savedUserId : auth.identity ?? ''
  const authSession = useMemo<AuthSession>(
    () => ({ ...auth, identity: identity || null }),
    [auth, identity],
  )
  const request = useCallback(
    async <T,>(path: string, options: RequestInit = {}): Promise<T> => {
      const headers = new Headers(await authSession.getHeaders())
      if (options.body) headers.set('Content-Type', 'application/json')
      const result = await fetch(`${API_BASE}${path}`, { ...options, headers })
      const text = await result.text()
      let payload: unknown = null
      if (text) {
        try { payload = JSON.parse(text) } catch { payload = text }
      }
      if (!result.ok) throw new Error(errorMessage(payload, result.status))
      return payload as T
    },
    [authSession],
  )

  useEffect(() => {
    let active = true
    if (!identity) {
      return () => { active = false }
    }
    const requestKey = `${identity}:${refreshCounter}`
    request<{ items: DataSource[]; can_manage: boolean }>('/data-sources')
      .then((result) => {
        if (!active) return
        setSources(result.items)
        setCanManageSources(result.can_manage)
        const activeSources = result.items.filter((source) => source.is_active)
        setSelectedSource((previous) =>
          activeSources.some((source) => source.id === previous) ? previous : activeSources[0]?.id ?? '',
        )
      })
      .catch((reason: unknown) => {
        if (active) setError(reason instanceof Error ? reason.message : 'Could not load data sources.')
      })
      .finally(() => { if (active) setSourceListSettledKey(requestKey) })
    return () => { active = false }
  }, [identity, request, refreshCounter])

  useEffect(() => {
    let active = true
    if (!identity) {
      return () => { active = false }
    }
    request<{ items: QueryHistoryItem[] }>('/queries/history?limit=8')
      .then((result) => { if (active) setQueryHistoryState({ identity, items: result.items }) })
      .catch(() => { if (active) setQueryHistoryState({ identity, items: [] }) })
    return () => { active = false }
  }, [historyRefreshCounter, identity, request])

  useEffect(() => {
    let active = true
    if (!identity || !selectedSource) return
    const requestKey = `${selectedSource}:${refreshCounter}`
    request<SchemaResponse>(`/data-sources/${selectedSource}/schema`)
      .then((result) => {
        if (!active) return
        setSchemaState({
          sourceId: selectedSource,
          relations: result.schema.relations,
          schemaHash: result.schema_hash,
        })
      })
      .catch((reason: unknown) => {
        if (active) setError(reason instanceof Error ? reason.message : 'Could not inspect this schema.')
      })
      .finally(() => { if (active) setSchemaSettledKey(requestKey) })
    return () => { active = false }
  }, [identity, request, refreshCounter, selectedSource])

  const currentSchema = schemaState?.sourceId === selectedSource ? schemaState : null
  const queryHistory = queryHistoryState?.identity === identity ? queryHistoryState.items : []
  const relations = currentSchema?.relations ?? []
  const schemaHash = currentSchema?.schemaHash ?? ''
  const sourceBusy = Boolean(
    (identity && sourceListSettledKey !== `${identity}:${refreshCounter}`)
    || (selectedSource && schemaSettledKey !== `${selectedSource}:${refreshCounter}`),
  )
  const currentQuery = queryState?.sourceId === selectedSource ? queryState : null
  const response = currentQuery?.response ?? null
  const recentQuestion = currentQuery?.question ?? ''
  const selected = sources.find((source) => source.id === selectedSource)
  const activeSources = sources.filter((source) => source.is_active)
  const inactiveSources = sources.filter((source) => !source.is_active)
  const chart = getChartData(response?.data ?? null)

  function saveDevelopmentIdentity() {
    const value = devUserId.trim()
    if (!value) {
      setError('Enter an active local user ID to continue.')
      return
    }
    window.sessionStorage.setItem('database-insight-dev-user', value)
    setSavedUserId(value)
    auth.setDevelopmentIdentity?.(value)
    setError('')
  }

  function openSourceForm() {
    setError('')
    setShowSourceForm(true)
  }

  async function registerDataSource(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(sourceForm.password_reference.trim())) {
      setError('Enter the password environment variable name only. Do not paste the database password here.')
      return
    }
    setRegisteringSource(true)
    setError('')
    try {
      await request('/data-sources', {
        method: 'POST',
        body: JSON.stringify({
          ...sourceForm,
          port: sourceForm.port ? Number(sourceForm.port) : null,
        }),
      })
      setShowSourceForm(false)
      setSourceForm({
        name: '', database_type: 'postgresql', host: '', port: '', database_name: '',
        username: '', password_reference: '', ssl_mode: 'require',
      })
      setRefreshCounter((count) => count + 1)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'The data source could not be registered.')
    } finally {
      setRegisteringSource(false)
    }
  }

  async function setSourceStatus(source: DataSource, isActive: boolean) {
    setError('')
    try {
      await request(`/data-sources/${source.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ is_active: isActive }),
      })
      if (!isActive && selectedSource === source.id) setSelectedSource('')
      setRefreshCounter((count) => count + 1)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'The data source status could not be changed.')
    }
  }

  async function refreshSchema(source: DataSource) {
    setError('')
    setNotice('')
    setBusy(true)
    try {
      const result = await request<SchemaResponse>(`/data-sources/${source.id}/schema/refresh`, { method: 'POST' })
      setSchemaState({ sourceId: source.id, relations: result.schema.relations, schemaHash: result.schema_hash })
      setSchemaSettledKey(`${source.id}:${refreshCounter}`)
      setQueryState(null)
      setNotice(`Schema refreshed: ${result.schema.relations.length.toLocaleString()} tables and views found.`)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not refresh this schema.')
    } finally {
      setBusy(false)
    }
  }

  async function runQuery(nextQuestion = question) {
    const asked = nextQuestion.trim()
    if (!asked || !identity || busy) return
    if (asked.length < 3) {
      setError('Enter a complete question, for example "Total sales by month for 2024".')
      return
    }
    const sourceId = selectedSource
    setBusy(true)
    setError('')
    setQueryState(null)
    // Clear the box as soon as the question is sent; the question stays
    // visible on the answer card and in recent questions.
    setQuestion('')
    try {
      const result = await request<QueryResponse>('/queries', {
        method: 'POST',
        body: JSON.stringify({ data_source_id: sourceId || null, question: nextQuestion.trim() }),
      })
      setQueryState({ sourceId, question: nextQuestion.trim(), response: result })
      setHistoryRefreshCounter((count) => count + 1)
      if (result.status === 'error' || result.status === 'rejected') setError(result.message)
    } catch (reason) {
      // Nothing was answered, so give the question back for a retry.
      setQuestion((current) => current || asked)
      setError(reason instanceof Error ? reason.message : 'The query could not be completed.')
    } finally {
      setBusy(false)
    }
  }

  function exportPdfReport() {
    if (!response?.data || !selected) return
    void downloadPdfReport({
      question: recentQuestion,
      sourceName: selected.name,
      databaseType: selected.database_type,
      status: response.status,
      message: response.message,
      generatedSql: response.generated_sql,
      schemaSnapshotId: response.schema_snapshot_id,
      data: response.data,
    }).catch(() => setError('The PDF report could not be generated.'))
  }

  function handleQuestionKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      void runQuery()
    }
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a className="brand" href="#workspace" aria-label="Database Insight home">
          <span className="brand-mark"><Activity size={18} strokeWidth={2.5} /></span>
          <span>Database<span className="brand-light">Insight</span></span>
        </a>

        <div className="workspace-label">WORKSPACE</div>
        <button className="nav-item active" type="button">
          <MessageSquareText size={17} /><span>Ask your data</span><span className="nav-indicator" />
        </button>
        <div className="nav-item muted"><Layers3 size={17} /><span>Saved insights</span><span className="soon-tag">SOON</span></div>

        {auth.mode === 'development' && (
          <section className="dev-access">
            <div className="section-heading"><span>LOCAL ACCESS</span><LockKeyhole size={13} /></div>
            <label className="visually-hidden" htmlFor="dev-user-id">Active local user ID</label>
            <input
              id="dev-user-id"
              value={devUserId}
              onChange={(event) => setDevUserId(event.target.value)}
              onKeyDown={(event) => event.key === 'Enter' && saveDevelopmentIdentity()}
              placeholder="Active local user UUID"
              spellCheck={false}
            />
            <button type="button" className="identity-save" onClick={saveDevelopmentIdentity}>
              {savedUserId ? <Check size={14} /> : <LogIn size={14} />}
              {savedUserId ? 'Update user' : 'Connect local user'}
            </button>
            <p>Development identity is enabled only by the local profile.</p>
          </section>
        )}

        <section className="source-section">
          <div className="section-heading">
            <span>DATA SOURCES</span>
            <div className="source-tools"><button type="button" aria-label="Refresh data sources" onClick={() => { setError(''); setRefreshCounter((count) => count + 1) }}><RefreshCw size={13} /></button>{canManageSources && <button type="button" aria-label="Open data source setup" onClick={openSourceForm}><Plus size={14} /></button>}</div>
          </div>
          <label className="source-select-wrap" htmlFor="source-select">
            <Database size={16} />
            <select id="source-select" value={selectedSource} onChange={(event) => { setError(''); setSelectedSource(event.target.value) }} disabled={!identity || sourceBusy || activeSources.length === 0}>
              <option value="">{!identity ? 'Connect a user first' : sourceBusy ? 'Loading sources…' : 'Choose a data source'}</option>
              {activeSources.map((source) => <option key={source.id} value={source.id}>{source.name}</option>)}
            </select>
            <ChevronDown size={14} className="select-chevron" />
          </label>
          {selected && <div className="source-meta"><span className="connection-dot" /><span>{selected.database_type}</span>{schemaHash && <span className="schema-hash" title={schemaHash}>Schema current</span>}{canManageSources && <button type="button" className="source-status-action" onClick={() => void refreshSchema(selected)} disabled={busy || sourceBusy} title="Re-read tables and columns from the database" aria-label="Refresh schema metadata"><RefreshCw size={12} /></button>}{canManageSources && <button type="button" className="source-status-action" onClick={() => void setSourceStatus(selected, false)}>Disable</button>}</div>}
          {identity && activeSources.length === 0 && !sourceBusy && !error && <div className="empty-sources">No active sources have been configured for this tenant.</div>}
          {canManageSources && inactiveSources.length > 0 && <div className="inactive-sources"><div className="inactive-title">DISABLED SOURCES</div>{inactiveSources.map((source) => <div className="inactive-source" key={source.id}><span title={source.name}>{source.name}</span><button type="button" onClick={() => void setSourceStatus(source, true)}>Reactivate</button></div>)}</div>}
        </section>

        <section className="history-section">
          <div className="section-heading"><span>RECENT QUESTIONS</span><span className="count-pill">{queryHistory.length}</span></div>
          {queryHistory.length ? <div className="history-list">{queryHistory.map((item) => <button className="history-item" key={item.query_id} type="button" title={item.question ?? 'Earlier query'} onClick={() => { if (item.data_source_id && activeSources.some((source) => source.id === item.data_source_id)) setSelectedSource(item.data_source_id); setQuestion(item.question ?? '') }}><span>{item.question || 'Earlier query'}</span><small>{item.status}{item.ai_tokens_used ? ` · ${item.ai_tokens_used.toLocaleString()} tokens` : ''} · {new Date(item.created_at).toLocaleDateString()}</small></button>)}</div> : <div className="schema-placeholder">Your recent questions will appear here.</div>}
        </section>

        <section className="schema-section">
          <div className="section-heading"><span>SCHEMA EXPLORER</span><span className="count-pill">{relations.length}</span></div>
          {sourceBusy && selectedSource ? (
            <div className="schema-loading"><LoaderCircle size={14} className="spin" /> Reading metadata</div>
          ) : relations.length ? (
            <div className="relation-list">
              {relations.map((relation) => (
                <details className="relation-item" key={`${relation.schema ?? ''}.${relation.name}`}>
                  <summary><Table2 size={15} /><span>{relation.name}</span><span className="column-count">{relation.columns.length}</span></summary>
                  <div className="column-list">{relation.columns.map((column) => <div className="column-item" key={column.name} title={`${column.name} · ${column.data_type}`}><span>{column.name}</span><small>{column.data_type}</small></div>)}</div>
                </details>
              ))}
            </div>
          ) : <div className="schema-placeholder">Choose a source to inspect its tables and columns.</div>}
        </section>

        <div className="sidebar-footer">
          <div className="security-note"><ShieldCheck size={16} /><span>Read-only SQL validation enabled</span></div>
          <button className="help-link" type="button"><CircleHelp size={15} /> Help & documentation <ArrowUpRight size={13} /></button>
        </div>
      </aside>

      <main className="main-panel" id="workspace">
        <header className="topbar">
          <div className="breadcrumbs"><span>Workspace</span><span className="crumb-slash">/</span><strong>Ask your data</strong></div>
          <div className="topbar-right">
            {canManageSources && <button type="button" className="mobile-add-source" onClick={openSourceForm}><Plus size={14} /><span>Add source</span></button>}
            <span className={`environment-chip ${APP_ENVIRONMENT}`} title={`Application profile: ${APP_ENVIRONMENT}`}><span />{ENVIRONMENT_LABELS[APP_ENVIRONMENT] ?? APP_ENVIRONMENT}</span>
            <span className={`auth-chip ${auth.mode}`}><span className="auth-dot" />{auth.mode === 'development' ? 'Local development' : 'Microsoft Entra'}</span>
            {auth.mode === 'entra' && (auth.identity ? (
              <button type="button" className="account-button" onClick={() => void auth.signOut?.()} title="Sign out"><span className="avatar">{auth.identity.slice(0, 1).toUpperCase()}</span><span className="account-name">{auth.identity}</span><LogOut size={15} /></button>
            ) : <button type="button" className="sign-in-button" onClick={() => void auth.signIn?.()}><LogIn size={15} /> Sign in</button>)}
          </div>
        </header>

        <div className="content-wrap">
          <div className="page-intro"><div className="eyebrow"><span className="eyebrow-line" /> DATA WORKSPACE</div><h1>Ask your data<span className="title-period">.</span></h1><p>Turn a question into a clear, schema-grounded answer.</p></div>

          <section className="query-composer" aria-label="Ask a question about your data">
            <div className="composer-topline">
              <div className="composer-label"><span className="sparkle-icon"><Sparkles size={15} /></span><span>NEW QUESTION</span></div>
              <div className="composer-source"><Database size={14} /><span>{selected?.name ?? 'No source selected'}</span>{selected && <span className="source-type">{selected.database_type}</span>}</div>
            </div>
            <textarea value={question} onChange={(event) => setQuestion(event.target.value)} onKeyDown={handleQuestionKeyDown} placeholder="Ask a general question or ask about your data…" maxLength={2000} disabled={!identity || busy} aria-label="Question" />
            <div className="composer-bottomline">
              <div className="composer-hint"><span className="kbd">↵</span> to ask <span className="hint-separator">·</span> <span className="kbd">shift</span> + <span className="kbd">↵</span> for a new line</div>
              <div className="composer-actions"><span className="char-count">{question.length}/2000</span><button type="button" className="run-button" onClick={() => void runQuery()} disabled={!identity || !question.trim() || busy || sourceBusy}>{busy ? <LoaderCircle size={16} className="spin" /> : <Play size={15} fill="currentColor" />}{busy ? 'Working…' : sourceBusy ? 'Loading…' : 'Ask'}</button></div>
            </div>
          </section>

          <div className="suggestion-row"><span className="suggestion-label">TRY ASKING</span>{['What can you help me with?', 'Show recent records', 'How many rows are in each table?'].map((sample) => <button className="suggestion-chip" key={sample} onClick={() => { setQuestion(sample); if (identity) void runQuery(sample) }} type="button" disabled={!identity || busy}>{sample}</button>)}</div>

          {error && <div className="error-banner" role="alert"><CircleHelp size={17} /><span>{error}</span><button type="button" onClick={() => setError('')} aria-label="Dismiss error">×</button></div>}
          {notice && <div className="notice-banner" role="status"><Check size={16} /><span>{notice}</span><button type="button" onClick={() => setNotice('')} aria-label="Dismiss message">×</button></div>}

          {!identity && auth.mode === 'development' && <section className="welcome-card"><div className="welcome-icon"><LockKeyhole size={20} /></div><div><span className="welcome-step">STEP 1</span><h2>Connect your local user</h2><p>Enter the UUID of an active local user in the left panel. The API checks the user and tenant before showing any data.</p></div></section>}
          {identity && !selectedSource && !sourceBusy && sources.length === 0 && <section className="welcome-card"><div className="welcome-icon"><Database size={20} /></div><div><span className="welcome-step">NEXT STEP</span><h2>No data sources yet</h2><p>{canManageSources ? 'Add a read-only database connection to begin exploring your data.' : 'Ask your tenant administrator to add a read-only database connection.'}</p></div>{canManageSources && <button type="button" className="welcome-action" onClick={openSourceForm}><Plus size={15} /> Add data source</button>}</section>}

          {busy && <section className="loading-card" aria-live="polite"><div className="loading-orbit"><Sparkles size={19} /></div><div><strong>Working through your question</strong><p>Reviewing schema, validating SQL, and reading a bounded result.</p></div><LoaderCircle size={17} className="spin loading-spinner" /></section>}

          {response && !busy && (
            <section className="result-card">
              <div className="result-header"><div className="result-title-wrap"><span className={`result-status ${response.status}`}><span /></span><div><div className="result-heading">{response.status === 'completed' ? 'Query complete' : response.status === 'answered' ? 'AI answer' : response.status === 'clarification' ? 'More context needed' : response.status === 'rejected' ? 'Query blocked' : response.status === 'budget_exceeded' ? 'Daily AI token limit reached' : 'Request unavailable'}</div><div className="result-subtitle">{recentQuestion}{response.ai_tokens_used ? ` · ${response.ai_tokens_used.toLocaleString()} AI tokens` : ''}</div></div></div>{response.data && <div className="export-actions"><button type="button" className="export-button" onClick={exportPdfReport}><FileDown size={15} /> Export PDF report</button><button type="button" className="export-button secondary" onClick={() => downloadCsv(response.data!)}><Download size={15} /> CSV</button></div>}</div>
              <div className={`result-message ${response.status}`}>{response.message}</div>
              {!response.data && (['clarification', 'error', 'rejected'].includes(response.status) || (response.suggestions?.length ?? 0) > 0) && <div className="retry-suggestions" aria-label="Suggested questions"><span>{response.status === 'answered' ? 'ASK YOUR DATA' : 'CLOSEST QUESTIONS I CAN ANSWER'}</span>{(response.suggestions?.length ? response.suggestions : getRetrySuggestions(relations)).map((sample) => <button className="suggestion-chip" key={sample} onClick={() => { setQuestion(sample); void runQuery(sample) }} type="button" disabled={!identity || busy || !selectedSource}>{sample}</button>)}</div>}
              {response.generated_sql && <div className="sql-panel"><button type="button" className="sql-heading" onClick={() => setShowSql((visible) => !visible)}><span><FileCode2 size={15} /> GENERATED SQL</span><ChevronDown size={15} className={showSql ? '' : 'rotated'} /></button>{showSql && <pre><code>{response.generated_sql}</code></pre>}</div>}
              {response.data && <>
                <div className="result-toolbar"><div><Table2 size={15} /><strong>Results</strong><span>{response.data.row_count.toLocaleString()} row{response.data.row_count === 1 ? '' : 's'}</span>{response.data.truncated && <span className="truncated-label">Result limit reached</span>}</div><span className="snapshot-label" title={response.schema_snapshot_id ?? undefined}><Braces size={13} /> Schema version saved</span></div>
                {chart && <div className="chart-panel"><div className="chart-title"><span>QUICK VIEW</span><span>{chart.valueKey} by {chart.labelKey}</span></div><div className="chart-canvas"><Suspense fallback={<div className="chart-loading">Preparing chart…</div>}><QueryChart rows={chart.rows} /></Suspense></div></div>}
                <div className="table-scroll"><table><thead><tr>{response.data.columns.map((column) => <th key={column}>{column}</th>)}</tr></thead><tbody>{response.data.rows.map((row, index) => <tr key={index}>{response.data!.columns.map((column) => <td key={column}>{displayValue(row[column])}</td>)}</tr>)}</tbody></table>{response.data.rows.length === 0 && <div className="no-rows">The query returned no rows.</div>}</div>
              </>}
            </section>
          )}

          {identity && !response && !busy && <div className="quiet-empty"><div className="empty-graphic"><Search size={19} /><span /></div><strong>{selectedSource ? 'Your answer will appear here' : 'Ask a general question, or connect a data source'}</strong><span>{selectedSource ? 'General questions go to the AI assistant; questions about records use this data source.' : 'General chat works without a source. Connect one when you want answers from your data.'}</span></div>}
          <footer className="page-footer"><span><ShieldCheck size={13} /> Read queries are validated and row-limited</span><span>Database Insight AI <span className="footer-dot">·</span> Local-first</span></footer>
        </div>
      </main>
      {showSourceForm && <div className="modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && setShowSourceForm(false)}>
        <section className="source-dialog" role="dialog" aria-modal="true" aria-labelledby="source-dialog-title">
          <header><div><span className="eyebrow">TENANT ADMIN</span><h2 id="source-dialog-title">Connect a data source</h2></div><button type="button" className="dialog-close" onClick={() => setShowSourceForm(false)} aria-label="Close"><X size={18} /></button></header>
          <p>The API tests the connection and discovers schema before saving. Use a database account with SELECT-only permissions.</p>
          {error && <div className="source-form-error" role="alert">{error}</div>}
          <form onSubmit={(event) => void registerDataSource(event)}>
            <label>Display name<input required maxLength={200} value={sourceForm.name} onChange={(event) => setSourceForm({ ...sourceForm, name: event.target.value })} placeholder="Analytics warehouse" /></label>
            <div className="source-form-grid">
              <label>Database type<select value={sourceForm.database_type} onChange={(event) => setSourceForm({ ...sourceForm, database_type: event.target.value })}><option value="postgresql">PostgreSQL</option><option value="sqlserver">SQL Server</option><option value="mysql">MySQL</option><option value="oracle">Oracle</option></select></label>
              <label>Host<input required maxLength={255} value={sourceForm.host} onChange={(event) => setSourceForm({ ...sourceForm, host: event.target.value })} placeholder="db.example.internal" /></label>
              <label>Port<input type="number" min={1} max={65535} value={sourceForm.port} onChange={(event) => setSourceForm({ ...sourceForm, port: event.target.value })} placeholder="Default" /></label>
              <label>Database or service name<input required maxLength={255} value={sourceForm.database_name} onChange={(event) => setSourceForm({ ...sourceForm, database_name: event.target.value })} /></label>
              <label>Read-only username<input required maxLength={255} value={sourceForm.username} onChange={(event) => setSourceForm({ ...sourceForm, username: event.target.value })} /></label>
              <label>Password environment variable<input required maxLength={128} pattern="[A-Za-z_][A-Za-z0-9_]*" title="Enter an environment variable name, not the password value." autoComplete="off" spellCheck={false} value={sourceForm.password_reference} onChange={(event) => setSourceForm({ ...sourceForm, password_reference: event.target.value })} placeholder="WAREHOUSE_PASSWORD" /><small>Enter the variable name only. Never paste a password here. The password must already be configured on the API host.</small></label>
              <label>Connection security<select value={sourceForm.ssl_mode} onChange={(event) => setSourceForm({ ...sourceForm, ssl_mode: event.target.value })}><option value="require">Require encrypted connection</option><option value="verify-full">Verify server certificate</option><option value="disable">Disable encryption (local networks only)</option></select></label>
            </div>
            <footer><button type="button" className="dialog-cancel" onClick={() => setShowSourceForm(false)}>Cancel</button><button type="submit" className="dialog-submit" disabled={registeringSource}><Plus size={15} />{registeringSource ? 'Checking connection…' : 'Test and add source'}</button></footer>
          </form>
        </section>
      </div>}
    </div>
  )
}

export function DevelopmentApp() {
  const [userId, setUserId] = useState(() => window.sessionStorage.getItem('database-insight-dev-user') ?? '')
  const auth = useMemo<AuthSession>(() => ({
    mode: 'development',
    identity: userId || null,
    getHeaders: async (): Promise<Record<string, string>> =>
      userId ? { 'X-Dev-User-ID': userId } : {},
    setDevelopmentIdentity: setUserId,
  }), [userId])
  return <App auth={auth} key={userId} />
}

export function ConfigurationError({ message }: { message: string }) {
  return <div className="configuration-screen"><div className="configuration-card"><div className="brand-mark"><Braces size={18} /></div><h1>Configuration required</h1><p>{message}</p></div></div>
}

export default DevelopmentApp
