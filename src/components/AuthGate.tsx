import type { ReactNode } from 'react'
import { useAuth } from '../context/auth'
import { useI18n } from '../i18n/context'
import AuthPage from './AuthPage'
import './AuthPage.css'

/**
 * 登录门禁：未登录一律渲染登录页；本地有 token 时先等 /auth/me 校验通过再进业务页面。
 * 这样失效 token 不会让业务页面闪一下，也避免未登录时发起业务请求。
 */
export default function AuthGate({ children }: { children: ReactNode }) {
  const { t } = useI18n()
  const { isAuthenticated, verifying } = useAuth()

  if (!isAuthenticated) return <AuthPage />

  if (verifying) {
    return (
      <div className="auth-boot">
        <span className="auth-spinner" aria-hidden="true" />
        <span role="status">{t('auth.boot')}</span>
      </div>
    )
  }

  return <>{children}</>
}
