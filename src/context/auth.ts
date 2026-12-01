import { createContext, useContext } from 'react'
import type { AuthUser } from '../utils/auth'

export interface AuthContextValue {
  /** 当前登录用户；未登录为 null */
  user: AuthUser | null
  /** 当前有效 token；未登录为空串 */
  token: string
  /** 是否有本地登录态（token 未过期） */
  isAuthenticated: boolean
  /** 是否正在向后端校验 token（启动时短暂出现） */
  verifying: boolean
  /** 手机号 + 密码登录 */
  loginWithPassword: (phone: string, password: string) => Promise<void>
  /** 手机号 + 验证码登录 */
  loginWithSms: (phone: string, code: string) => Promise<void>
  /** 注册并自动登录 */
  register: (phone: string, code: string, password: string, nickname: string) => Promise<void>
  /** 退出登录：清除本地登录态 */
  logout: () => void
}

export const AuthContext = createContext<AuthContextValue | null>(null)

/** 读取登录上下文；必须在 AuthProvider 内部使用 */
export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth 必须在 AuthProvider 内部使用')
  return ctx
}
