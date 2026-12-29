import { useEffect, useRef } from 'react'
import './LectureNotes.css'

/** 笔记中的一页：新课件按独立语音分段，老课件为只读全文行 */
export interface NotePageData {
  /** 从 1 开始的页码 */
  page: number
  /** 页面标题 */
  title: string
  /** 逐段讲解文本 */
  segments: string[]
  /** 是否为新课件（有按段合成的语音，可点读） */
  segmented: boolean
}

export interface LectureNotesProps {
  pages: NotePageData[]
  /** 当前正在讲解的页码（从 1 开始） */
  currentPage: number
  /** 播放器当前页（0 起）与当前段（0 起） */
  activeSeg: { page: number; seg: number } | null
  /** 仅当前页点击段时触发，绝不影响翻页 */
  onPlaySegment: (seg: number) => void
}

export default function LectureNotes({
  pages,
  currentPage,
  activeSeg,
  onPlaySegment,
}: LectureNotesProps) {
  const currentCardRef = useRef<HTMLElement>(null)

  useEffect(() => {
    currentCardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  }, [currentPage])

  const hasAny = pages.some((page) => page.segments.length > 0)
  if (!hasAny) {
    return (
      <div className="ln-empty">
        <p>当前课件暂无讲解笔记</p>
      </div>
    )
  }

  const hasLegacy = pages.some((page) => !page.segmented && page.segments.length > 0)
  const playingPage = activeSeg ? activeSeg.page + 1 : -1

  return (
    <div className="ln-scroll" role="region" aria-label="课件讲解笔记">
      {hasLegacy && (
        <p className="ln-legacy">该课件为旧版，笔记仅支持阅读，暂不支持点读</p>
      )}
      {pages.map((item) => {
        const isCurrent = item.page === currentPage
        const playable = isCurrent && item.segmented
        return (
          <section
            key={item.page}
            ref={isCurrent ? currentCardRef : undefined}
            className={`ln-page${isCurrent ? ' is-current' : ' is-muted'}`}
          >
            <div className="ln-page-head">
              <span className="ln-page-no">
                <i className="ln-dot" aria-hidden="true" />
                第 {item.page} 页
              </span>
              {isCurrent && <span className="ln-badge">当前页</span>}
            </div>
            <h3 className="ln-page-title">{item.title}</h3>
            <ul className="ln-segs">
              {item.segments.map((text, seg) => {
                const isPlaying =
                  isCurrent && playingPage === currentPage && activeSeg?.seg === seg
                return (
                  <li key={seg}>
                    <button
                      type="button"
                      className={`ln-seg${isPlaying ? ' is-playing' : ''}${playable ? ' is-playable' : ''}`}
                      disabled={!playable}
                      onClick={() => {
                        if (playable) onPlaySegment(seg)
                      }}
                      aria-current={isPlaying ? 'true' : undefined}
                      title={playable ? '点击从本段开始朗读' : undefined}
                    >
                      <span className="ln-seg-icon" aria-hidden="true">
                        <svg viewBox="0 0 16 16" fill="none">
                          <path
                            d="M8 2.2a3.1 3.1 0 0 0-3.1 3.1v2.4L3.4 10v1.1h9.2V10l-1.5-2.3V5.3A3.1 3.1 0 0 0 8 2.2Z"
                            stroke="currentColor"
                            strokeWidth="1.2"
                            strokeLinejoin="round"
                          />
                          <path
                            d="M6.4 12.5a1.6 1.6 0 0 0 3.2 0"
                            stroke="currentColor"
                            strokeWidth="1.2"
                            strokeLinecap="round"
                          />
                        </svg>
                      </span>
                      <span className="ln-seg-text">{text}</span>
                    </button>
                  </li>
                )
              })}
            </ul>
          </section>
        )
      })}
    </div>
  )
}
