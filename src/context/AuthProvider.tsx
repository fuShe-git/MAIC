import { useCallback, useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import {
  fetchMe,
  loginWithPassword as apiLoginWithPassword,
  loginWithSms as apiLoginWithSms,
  logoutRequest,
  registerAccount,
} from '../api/auth'
import type { AuthResponse } from '../api/auth'
import { AUTH_EXPIRED_EVENT, clearAuth, readAuth, saveAuth } from '../utils/auth'
import type { StoredAuth } from '../utils/auth'
import { AuthContext } from './auth'

/** setTimeout 的最大延迟（约 24.8 天），超过会被浏览器当成 0 立即触发 */
const MAX_TIMEOUT = 2 ** 31 - 1

/**
 * 登录态 Provider：
 * - 初始化从 localStorage 读取，过期即视为未登录；
 * - 进入应用前用 /auth/me 校验 token，401 时由 http 层广播事件统一清理；
 * - 定时器兜底：token 到期立即退出登录，不依赖下一次接口请求。
 */
export default function AuthProvider({ children }: { children: ReactNode }) {
  const [auth, setAuth] = useState<StoredAuth | null>(() => readAuth())
  // 本地有 token 时先标记「校验中」，避免失效 token 让业务页面闪一下
  const [verifying, setVerifying] = useState(() => Boolean(readAuth()))

  const clear = useCallback(() => {
    clearAuth()
    setAuth(null)
    setVerifying(false)
  }, [])

  /** 保存登录响应：后端 expiresAt 是秒，本地统一存毫秒 */
  const applyAuth = useCallback((res: AuthResponse) => {
    const next: StoredAuth = {
      token: res.token,
      expiresAt: res.expiresAt * 1000,
      user: res.user,
    }
    saveAuth(next)
    setAuth(next)
    setVerifying(false)
  }, [])

  // 401 广播：token 失效时统一清理，所有页面自动回到登录页
  useEffect(() => {
    const onExpired = () => clear()
    window.addEventListener(AUTH_EXPIRED_EVENT, onExpired)
    return () => window.removeEventListener(AUTH_EXPIRED_EVENT, onExpired)
  }, [clear])

  // 启动时向后端校验一次 token；网络异常保留本地登录态，避免服务抖动误踢用户
  useEffect(() => {
    const current = readAuth()
    // 没有本地登录态时 verifying 初值已是 false，这里不能再同步 setState（会触发级联渲染）
    if (!current) return

    let cancelled = false
    fetchMe()
      .then((user) => {
        if (cancelled) return
        const next = { ...current, user }
        saveAuth(next)
        setAuth(next)
      })
      .catch(() => {
        // 401 已由 http 层广播事件清理；其它错误（网络/服务不可用）不登出
      })
      .finally(() => {
        if (!cancelled) setVerifying(false)
      })

    return () => {
      cancelled = true
    }
  }, [])

  // 到期自动退出：7 天后即使一直停在页面也会被清理
  useEffect(() => {
    if (!auth) return
    const remaining = auth.expiresAt - Date.now()
    // 已过期时延迟设为 0，让 clear 在下一次宏任务执行，避免在 effect 体内同步 setState
    const timer = window.setTimeout(() => clear(), Math.max(0, Math.min(remaining, MAX_TIMEOUT)))
    return () => window.clearTimeout(timer)
  }, [auth, clear])

  const loginWithPassword = useCallback(
    async (phone: string, password: string) => {
      applyAuth(await apiLoginWithPassword(phone, password))
    },
    [applyAuth],
  )

  const loginWithSms = useCallback(
    async (phone: string, code: string) => {
      applyAuth(await apiLoginWithSms(phone, code))
    },
    [applyAuth],
  )

  const register = useCallback(
    async (phone: string, code: string, password: string, nickname: string) => {
      applyAuth(await registerAccount(phone, code, password, nickname))
    },
    [applyAuth],
  )

  const logout = useCallback(() => {
    // 先发起请求（此时 token 还在），再立即清理本地状态
    const request = logoutRequest().catch(() => undefined)
    clear()
    void request
  }, [clear])

  const value = useMemo(
    () => ({
      user: auth?.user ?? null,
      token: auth?.token ?? '',
      isAuthenticated: Boolean(auth?.token),
      verifying,
      loginWithPassword,
      loginWithSms,
      register,
      logout,
    }),
    [auth, verifying, loginWithPassword, loginWithSms, register, logout],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
