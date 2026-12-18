import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { sendSmsCode } from '../api/auth'
import type { SmsScene } from '../api/auth'
import { useAuth } from '../context/auth'
import { useI18n } from '../i18n/context'
import { useTheme } from '../theme/context'
import './AuthPage.css'

/** 与后端保持一致：中国大陆手机号 */
const PHONE_RE = /^1[3-9]\d{9}$/
/** 密码：8-64 位，至少一个字母 + 一个数字 */
const PASSWORD_RE = /^(?=.*[A-Za-z])(?=.*\d).{8,64}$/
/** 验证码重发间隔（秒），与后端 SMS_RESEND_INTERVAL_SECONDS 保持一致 */
const RESEND_SECONDS = 120

type Mode = 'login' | 'register'
type LoginTab = 'password' | 'sms'

function LockIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <rect x="5" y="10.5" width="14" height="9.5" rx="2.4" stroke="currentColor" strokeWidth="1.7" />
      <path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
    </svg>
  )
}

function SparkIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M12 3.5 13.9 9l5.6 1.9-5.6 1.9L12 18.4l-1.9-5.6L4.5 10.9 10.1 9 12 3.5Z" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" />
    </svg>
  )
}

function CheckIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="m5 12.5 4.2 4.2L19 6.8" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

function SunIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <circle cx="12" cy="12" r="4" stroke="currentColor" strokeWidth="1.7" />
      <path d="M12 3v2m0 14v2M3 12h2m14 0h2M5.6 5.6l1.4 1.4m10 10 1.4 1.4m0-12.8-1.4 1.4m-10 10L5.6 18.4" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
    </svg>
  )
}

function MoonIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M20 14.5A8.2 8.2 0 0 1 9.5 4a8.4 8.4 0 1 0 10.5 10.5Z" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" />
    </svg>
  )
}

/** 登录 / 注册页：手机号密码登录、手机号验证码登录、手机号验证码注册 */
export default function AuthPage() {
  const { t, lang, toggleLang } = useI18n()
  const { resolved, setMode: setThemeMode } = useTheme()
  const { loginWithPassword, loginWithSms, register } = useAuth()

  const [mode, setMode] = useState<Mode>('login')
  const [tab, setTab] = useState<LoginTab>('password')
  const [phone, setPhone] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [code, setCode] = useState('')
  const [nickname, setNickname] = useState('')
  const [agreed, setAgreed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [sending, setSending] = useState(false)
  const [countdown, setCountdown] = useState(0)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  // 倒计时：每秒减一，归零后允许重新发送
  useEffect(() => {
    if (countdown <= 0) return
    const timer = window.setTimeout(() => setCountdown((value) => value - 1), 1000)
    return () => window.clearTimeout(timer)
  }, [countdown])

  /** 切换登录方式或登录/注册，清空提示但保留手机号 */
  function switchTo(nextMode: Mode, nextTab: LoginTab = 'password') {
    setMode(nextMode)
    setTab(nextTab)
    setError('')
    setNotice('')
    setCode('')
    setPassword('')
    setConfirm('')
  }

  async function handleSendCode() {
    if (sending || countdown > 0) return
    if (!PHONE_RE.test(phone.trim())) {
      setError(t('auth.error.phone'))
      return
    }
    setSending(true)
    setError('')
    setNotice('')
    try {
      const scene: SmsScene = mode === 'register' ? 'register' : 'login'
      const res = await sendSmsCode(phone.trim(), scene)
      setCountdown(RESEND_SECONDS)
      setNotice(res.debugCode ? t('auth.codeDebug', { code: res.debugCode }) : t('auth.codeSent'))
    } catch (err) {
      setError(err instanceof Error ? err.message : t('auth.error.sendCode'))
    } finally {
      setSending(false)
    }
  }

  /** 提交前做本地校验，返回错误文案；空串表示通过 */
  function validate(): string {
    const trimmedPhone = phone.trim()
    if (!PHONE_RE.test(trimmedPhone)) return t('auth.error.phone')
    if (mode === 'register') {
      if (!PASSWORD_RE.test(password)) return t('auth.error.password')
      if (password !== confirm) return t('auth.error.passwordMismatch')
      if (!agreed) return t('auth.error.agreement')
      if (code.length !== 6) return t('auth.error.code')
      return ''
    }
    if (tab === 'password') {
      return password ? '' : t('auth.error.passwordRequired')
    }
    return code.length === 6 ? '' : t('auth.error.code')
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const message = validate()
    if (message) {
      setError(message)
      return
    }
    setBusy(true)
    setError('')
    setNotice('')
    try {
      if (mode === 'register') {
        await register(phone.trim(), code, password, nickname.trim())
      } else if (tab === 'password') {
        await loginWithPassword(phone.trim(), password)
      } else {
        await loginWithSms(phone.trim(), code)
      }
    } catch (err) {
      const fallback = mode === 'register' ? t('auth.error.register') : t('auth.error.login')
      setError(err instanceof Error ? err.message : fallback)
    } finally {
      setBusy(false)
    }
  }

  const codeField = (id: string) => (
    <div className="auth-field">
      <label htmlFor={id}>{t('auth.code')}</label>
      <div className="auth-code-row">
        <input
          id={id}
          className="auth-input"
          inputMode="numeric"
          autoComplete="one-time-code"
          maxLength={6}
          value={code}
          placeholder={t('auth.codePlaceholder')}
          onChange={(event) => setCode(event.target.value.replace(/\D/g, '').slice(0, 6))}
        />
        <button
          className="auth-send"
          type="button"
          disabled={sending || countdown > 0}
          onClick={handleSendCode}
        >
          {countdown > 0 ? t('auth.resendIn', { n: countdown }) : t('auth.sendCode')}
        </button>
      </div>
    </div>
  )

  const passwordField = (id: string, label: string, placeholder: string, value: string, onChange: (next: string) => void) => (
    <div className="auth-field">
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        className="auth-input"
        type="password"
        autoComplete={mode === 'register' ? 'new-password' : 'current-password'}
        value={value}
        placeholder={placeholder}
        onChange={(event) => onChange(event.target.value)}
      />
    </div>
  )

  return (
    <div className="auth-page">
      <div className="auth-glow auth-glow-a" aria-hidden="true" />
      <div className="auth-glow auth-glow-b" aria-hidden="true" />

      <div className="auth-controls">
        <button type="button" onClick={() => toggleLang()} title={t('auth.lang')} aria-label={t('auth.lang')}>
          <span>{lang === 'zh' ? '中' : 'EN'}</span>
        </button>
        <button
          type="button"
          onClick={() => setThemeMode(resolved === 'dark' ? 'light' : 'dark')}
          title={t('auth.theme')}
          aria-label={t('auth.theme')}
        >
          {resolved === 'dark' ? <SunIcon /> : <MoonIcon />}
        </button>
      </div>

      <div className="auth-layout">
        <section className="auth-brand">
          <div className="auth-logo">
            <img src="/img/bitbug_favicon.ico" alt="MAIC" />
            <span>MAIC</span>
          </div>
          <p className="auth-eyebrow">{t('auth.brandName')}</p>
          <h1 className="auth-tagline">{t('auth.tagline')}</h1>
          <p className="auth-desc">{t('auth.brandDesc')}</p>
          <ul className="auth-features">
            {([t('auth.feature1'), t('auth.feature2'), t('auth.feature3')] as string[]).map((item) => (
              <li key={item}>
                <SparkIcon />
                <span>{item}</span>
              </li>
            ))}
          </ul>
          <div className="auth-badge">
            <LockIcon />
            <span>{t('auth.security')}</span>
          </div>
        </section>

        <section className="auth-card" aria-live="polite">
          <header className="auth-card-head">
            <h2>{mode === 'login' ? t('auth.loginTitle') : t('auth.registerTitle')}</h2>
            <p>{mode === 'login' ? t('auth.loginSubtitle') : t('auth.registerSubtitle')}</p>
          </header>

          {mode === 'login' && (
            <div className="auth-tabs" role="tablist" aria-label={t('auth.login')}>
              <button
                type="button"
                role="tab"
                aria-selected={tab === 'password'}
                className={tab === 'password' ? 'is-active' : ''}
                onClick={() => switchTo('login', 'password')}
              >
                {t('auth.loginPassword')}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={tab === 'sms'}
                className={tab === 'sms' ? 'is-active' : ''}
                onClick={() => switchTo('login', 'sms')}
              >
                {t('auth.loginSms')}
              </button>
            </div>
          )}

          <form className="auth-form" onSubmit={handleSubmit} noValidate>
            <div className="auth-field">
              <label htmlFor="auth-phone">{t('auth.phone')}</label>
              <input
                id="auth-phone"
                className="auth-input"
                type="tel"
                inputMode="numeric"
                autoComplete="tel"
                maxLength={11}
                value={phone}
                placeholder={t('auth.phonePlaceholder')}
                onChange={(event) => setPhone(event.target.value.replace(/\D/g, '').slice(0, 11))}
              />
            </div>

            {mode === 'login' && tab === 'password' &&
              passwordField('auth-password', t('auth.password'), t('auth.passwordPlaceholder'), password, setPassword)}

            {mode === 'login' && tab === 'sms' && codeField('auth-login-code')}

            {mode === 'register' && (
              <>
                {codeField('auth-register-code')}
                {passwordField('auth-register-password', t('auth.password'), t('auth.passwordPlaceholder'), password, setPassword)}
                {passwordField('auth-confirm', t('auth.confirmPassword'), t('auth.confirmPasswordPlaceholder'), confirm, setConfirm)}
                <div className="auth-field">
                  <label htmlFor="auth-nickname">{t('auth.nickname')}</label>
                  <input
                    id="auth-nickname"
                    className="auth-input"
                    maxLength={32}
                    value={nickname}
                    placeholder={t('auth.nicknamePlaceholder')}
                    onChange={(event) => setNickname(event.target.value)}
                  />
                </div>
                <label className="auth-check">
                  <input
                    type="checkbox"
                    checked={agreed}
                    onChange={(event) => setAgreed(event.target.checked)}
                  />
                  <span>
                    {t('auth.agree')}
                    <span className="auth-agreement-link">{t('auth.agreement')}</span>
                  </span>
                </label>
              </>
            )}

            {error ? (
              <div className="auth-alert is-error" role="alert">
                {error}
              </div>
            ) : null}
            {notice ? (
              <div className="auth-alert is-notice" role="status">
                {notice}
              </div>
            ) : null}

            <button className="auth-submit" type="submit" disabled={busy}>
              {busy
                ? mode === 'register'
                  ? t('auth.registering')
                  : t('auth.loggingIn')
                : mode === 'register'
                  ? t('auth.registerBtn')
                  : t('auth.loginBtn')}
            </button>
          </form>

          <button
            className="auth-switch"
            type="button"
            onClick={() => switchTo(mode === 'login' ? 'register' : 'login')}
          >
            {mode === 'login' ? t('auth.toRegister') : t('auth.toLogin')}
          </button>

          <ul className="auth-card-foot" aria-hidden="true">
            <li>
              <CheckIcon />
              {t('auth.feature1')}
            </li>
            <li>
              <CheckIcon />
              {t('auth.feature3')}
            </li>
          </ul>
        </section>
      </div>
    </div>
  )
}
