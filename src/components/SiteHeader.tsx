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
        </nav>
      </div>
    </header>
  )
}
