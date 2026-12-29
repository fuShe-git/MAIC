import { useI18n } from '../i18n/context'
import './SiteHeader.css'

/** 首页通栏页眉：左侧品牌与首页导航，右侧沿用现有 TopBar 工具栏 */
export default function SiteHeader() {
  const { t } = useI18n()

  function goHome() {
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  return (
    <header className="site-header">
      <div className="site-header-inner">
        <button className="site-brand" type="button" onClick={goHome} aria-label="MAIC">
          <img className="site-brand-icon" src="/img/bitbug_favicon.ico" alt="" />
          <span className="site-brand-name">MAIC</span>
          <span className="site-brand-tag">{t('header.tagline')}</span>
        </button>

        <nav className="site-nav" aria-label={t('header.navAria')}>
          <button
            className="site-nav-link is-active"
            type="button"
            aria-current="location"
            onClick={goHome}
          >
            {t('header.home')}
          </button>
          <a
            className="site-nav-link site-nav-github"
            href="https://github.com/fuShe-git/MAIC"
            target="_blank"
            rel="noopener noreferrer"
            title="GitHub · fuShe-git/MAIC"
            aria-label="在 GitHub 中打开 MAIC 仓库（新窗口）"
          >
            <svg className="site-nav-github-icon" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
              <path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0 0 16 8c0-4.42-3.58-8-8-8Z" />
            </svg>
            <span>GitHub</span>
          </a>
        </nav>
      </div>
    </header>
  )
}
