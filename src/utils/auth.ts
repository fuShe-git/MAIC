/**
 * 登录态本地存储：token + 过期时间 + 用户信息。
 *
 * 专业名词：
 * - token（令牌）：后端签发的登录凭证，前端每次请求放在 Authorization 头里；
 * - 过期时间：后端 7 天有效，本地也存一份，避免过期后还拿死 token 发请求。
 *
 * 约定：
 * - localStorage 读写一律 try/catch（隐私模式、存储满时不能影响页面）；
 * - 读取时发现已过期立即清除，保证「到期自动退出登录」。
 */

/** 用户公开信息（后端绝不返回密码哈希） */
export interface AuthUser {
  id: string
  phone: string
  nickname: string
  createdAt?: string
  lastLoginAt?: string
}

/** 本地保存的完整登录态；expiresAt 为毫秒时间戳 */
export interface StoredAuth {
  token: string
  expiresAt: number
  user: AuthUser
}

/** token 失效时广播的事件名，由 AuthProvider 统一监听并清理登录态 */
export const AUTH_EXPIRED_EVENT = 'maic:auth-expired'

const TOKEN_KEY = 'maic.auth.token'
const EXPIRES_KEY = 'maic.auth.expiresAt'
const USER_KEY = 'maic.auth.user'

/** 保存登录态（expiresAt 传毫秒时间戳） */
export function saveAuth(auth: StoredAuth): void {
  try {
    localStorage.setItem(TOKEN_KEY, auth.token)
    localStorage.setItem(EXPIRES_KEY, String(auth.expiresAt))
    localStorage.setItem(USER_KEY, JSON.stringify(auth.user))
  } catch {
    // 写不进去时当前会话仍可用，只是刷新页面后需要重新登录
  }
}

/** 清除登录态 */
export function clearAuth(): void {
  try {
    localStorage.removeItem(TOKEN_KEY)
    localStorage.removeItem(EXPIRES_KEY)
    localStorage.removeItem(USER_KEY)
  } catch {
    // 忽略清理失败
  }
}

/** 读取登录态；缺失、损坏或已过期时返回 null（过期会顺手清除） */
export function readAuth(): StoredAuth | null {
  try {
    const token = localStorage.getItem(TOKEN_KEY)
    const expiresRaw = localStorage.getItem(EXPIRES_KEY)
    const userRaw = localStorage.getItem(USER_KEY)
    if (!token || !expiresRaw || !userRaw) return null

    const expiresAt = Number(expiresRaw)
    if (!Number.isFinite(expiresAt) || expiresAt <= Date.now()) {
      clearAuth()
      return null
    }

    const user = JSON.parse(userRaw) as AuthUser
    if (!user || typeof user !== 'object' || !user.id) {
      clearAuth()
      return null
    }
    return { token, expiresAt, user }
  } catch {
    clearAuth()
    return null
  }
}

/** 取当前有效 token；没有或已过期返回空串 */
export function getToken(): string {
  return readAuth()?.token ?? ''
}

/** 广播 token 失效事件（401 时由 http 层调用） */
export function notifyAuthExpired(): void {
  try {
    window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT))
  } catch {
    // 极端环境没有 window：忽略
  }
}
