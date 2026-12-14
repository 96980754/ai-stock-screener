import axios from 'axios'

const api = axios.create({
  baseURL: `${import.meta.env.BASE_URL}api`,
  timeout: 15000,
})

export function getSentimentLatest(date) {
  const params = date ? { date } : {}
  return api.get('/sentiment/latest', { params })
}

export function getSentimentHistory(days = 30) {
  return api.get('/sentiment/history', { params: { days } })
}

export function getSignals({ date, tag, sector, favoritesOnly, includeUntradable, sortBy } = {}) {
  const params = {}
  if (date) params.date = date
  if (tag && tag !== 'ALL') params.tag = tag
  if (sector) params.sector = sector
  if (favoritesOnly) params.favorites_only = true
  if (includeUntradable) params.include_untradable = true
  if (sortBy) params.sort_by = sortBy
  return api.get('/signals', { params })
}

export function getFavorites() {
  return api.get('/favorites')
}

export function toggleFavorite(symbol, payload = {}) {
  return api.post(`/favorites/${symbol}/toggle`, payload)
}

export function getKline(symbol, { endDate, limit } = {}) {
  const params = {}
  if (endDate) params.end_date = endDate
  if (limit) params.limit = limit
  return api.get(`/kline/${symbol}`, { params })
}

export function getJournal({ symbol, planDate, status } = {}) {
  const params = {}
  if (symbol) params.symbol = symbol
  if (planDate) params.plan_date = planDate
  if (status) params.status = status
  return api.get('/journal', { params })
}

export function createJournal(data) {
  return api.post('/journal', data)
}

export function updateJournal(id, data) {
  return api.patch(`/journal/${id}`, data)
}

export function deleteJournal(id) {
  return api.delete(`/journal/${id}`)
}

export function getSystemStatus() {
  return api.get('/system/status')
}

export function triggerSeedDemo() {
  return api.post('/system/seed-demo')
}

export function getTrackingOverview({ days = 20, tag = 'ALL', verdict = 'ALL' } = {}) {
  return api.get('/tracking/overview', { params: { days, tag, verdict } })
}

export function refreshTrackingOpen() {
  return api.post('/tracking/refresh-open')
}

export function getPushInfo() {
  return api.get('/system/push-info')
}
