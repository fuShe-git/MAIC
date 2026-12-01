import { API_BASE, fetchJson } from './http'
import type { AuthUser } from '../utils/auth'

/** 验证码场景：register 注册、login 登录，两类验证码不通用 */
export type SmsScene = 'register' | 'login'

/** 登录/注册成功后的统一响应；expiresAt 为秒级时间戳 */
export interface AuthResponse {
  token: string
  expiresAt: number
  user: AuthUser
}

export interface SendSmsResponse {
  sent: boolean
  /** 验证码有效期（秒），前端据此续上倒计时 */
  expiresIn: number
  /** 仅后端调试模式返回：方便本地没有短信服务时联调 */
  debugCode?: string
}

/** 发送短信验证码 */
export function sendSmsCode(phone: string, scene: SmsScene): Promise<SendSmsResponse> {
  return fetchJson<SendSmsResponse>(`${API_BASE}/auth/sms/send`, {
    method: 'POST',
    body: JSON.stringify({ phone, scene }),
  })
}

/** 手机号 + 验证码 + 密码注册；注册成功直接返回登录态 */
export function registerAccount(
  phone: string,
  code: string,
  password: string,
  nickname: string,
): Promise<AuthResponse> {
  return fetchJson<AuthResponse>(`${API_BASE}/auth/register`, {
    method: 'POST',
    body: JSON.stringify({ phone, code, password, nickname }),
  })
}

/** 手机号 + 密码登录 */
export function loginWithPassword(phone: string, password: string): Promise<AuthResponse> {
  return fetchJson<AuthResponse>(`${API_BASE}/auth/login/password`, {
    method: 'POST',
    body: JSON.stringify({ phone, password }),
  })
}

/** 手机号 + 验证码登录 */
export function loginWithSms(phone: string, code: string): Promise<AuthResponse> {
  return fetchJson<AuthResponse>(`${API_BASE}/auth/login/sms`, {
    method: 'POST',
    body: JSON.stringify({ phone, code }),
  })
}

/** 获取当前用户：进入应用前校验本地 token 是否仍然有效 */
export function fetchMe(): Promise<AuthUser> {
  return fetchJson<AuthUser>(`${API_BASE}/auth/me`)
}

/** 退出登录：JWT 无状态，服务端只确认 token 有效，真正清理由前端完成 */
export function logoutRequest(): Promise<{ ok: boolean }> {
  return fetchJson<{ ok: boolean }>(`${API_BASE}/auth/logout`, { method: 'POST' })
}
