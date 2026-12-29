/** 下发到课件 / 视频的播放设置 */
export interface CourseSettings {
  autoPlay: boolean
  rate: number
  volume: number
}

/** 课件 HTML 每页 iframe 的 data-segments 数组元素 */
export interface PageSegmentPayload {
  /** 该段讲稿正文（不含「标题：」前缀） */
  t: string
  /** 该段音频地址（OSS 直链或 base64 data URI，空串表示无音频） */
  a: string
  /** 该段时长（秒） */
  d: number
}

/** 课件 iframe 暴露的播放状态 */
export interface CoursePlaybackState {
  /** 当前页下标（0 起） */
  page: number
  /** 当前页内正在播放的段下标（0 起；无分段页为 -1） */
  seg: number
  /** 是否正在播放 */
  playing: boolean
  /** 当前页分段数（无分段页为 0） */
  segCount: number
}

interface CourseApi {
  setAutoPlay?: (enabled: boolean) => void
  setRate?: (rate: number) => void
  setVolume?: (volume: number) => void
  /** 直接切到指定页（0 起）；旧课件没有该接口 */
  goTo?: (index: number) => void
  /** 在当前页内跳到指定段并从该段播到页尾；旧课件没有该接口 */
  playSegment?: (seg: number) => boolean
  /** 读取当前页/当前段/播放态；旧课件没有该接口 */
  getState?: () => CoursePlaybackState
  /** 流程图：推进到指定节点（传节点 id，不带 #node- 前缀） */
  revealNode?: (id: string) => void
  /** 流程图：重置到第 1 步 */
  resetDiagram?: () => void
}

type CourseWindow = Window & { __coursePlayer?: CourseApi }

const VOLUME_KEY = 'maic.course.volume'
const endedGuards = new WeakMap<Document, (event: Event) => void>()
let warnedOnce = false

/** 音量限制在 0~1，非法值回退为 1 */
export function clampVolume(value: number): number {
  return Number.isFinite(value) ? Math.min(1, Math.max(0, value)) : 1
}

/** 读取本地保存的音量，隐私模式或数据损坏时回退为 1 */
export function readStoredVolume(): number {
  try {
    const raw = window.localStorage.getItem(VOLUME_KEY)
    if (raw === null) return 1
    return clampVolume(Number(raw))
  } catch (error) {
    console.error('读取本地音量设置失败', error)
    return 1
  }
}

/** 音量持久化，只保存数字 */
export function storeVolume(volume: number): void {
  try {
    window.localStorage.setItem(VOLUME_KEY, String(clampVolume(volume)))
  } catch (error) {
    console.error('保存本地音量设置失败', error)
  }
}

function getCourseApi(frame: HTMLIFrameElement | null): CourseApi | null {
  const api = (frame?.contentWindow as CourseWindow | undefined)?.__coursePlayer
  return api && typeof api === 'object' ? api : null
}

/** 旧课件没有控制接口：在 document 捕获阶段拦住 ended，避免内部自动翻页 */
function setLegacyAutoPlayGuard(doc: Document, enabled: boolean): void {
  const existing = endedGuards.get(doc)
  if (existing) {
    doc.removeEventListener('ended', existing, true)
    endedGuards.delete(doc)
  }
  if (enabled) return
  const guard = (event: Event) => event.stopPropagation()
  doc.addEventListener('ended', guard, true)
  endedGuards.set(doc, guard)
}

/**
 * 向同源课件 iframe 下发设置。
 * 返回 true 表示使用了课件暴露的控制接口，false 表示走了旧课件兼容模式。
 */
export function applyCourseSettings(
  frame: HTMLIFrameElement | null,
  settings: CourseSettings,
): boolean {
  const doc = frame?.contentDocument
  if (!doc) return false

  const api = getCourseApi(frame)
  if (api) {
    api.setAutoPlay?.(settings.autoPlay)
    api.setRate?.(settings.rate)
    api.setVolume?.(settings.volume)
    return true
  }

  if (!warnedOnce) {
    console.warn('当前课件未提供播放控制接口，已启用兼容模式')
    warnedOnce = true
  }

  const audio = doc.getElementById('player') as HTMLAudioElement | null
  if (audio) {
    audio.playbackRate = settings.rate
    audio.volume = clampVolume(settings.volume)
    setLegacyAutoPlayGuard(doc, settings.autoPlay)
  }
  return false
}

/**
 * 请求课件切到指定页（0 起）。
 * 返回 true 表示新课件已接住请求；旧课件返回 false，由调用方用 prev/next 兼容。
 */
export function goToCoursePage(frame: HTMLIFrameElement | null, index: number): boolean {
  const api = getCourseApi(frame)
  if (!api?.goTo || !Number.isFinite(index)) return false
  api.goTo(Math.max(0, Math.trunc(index)))
  return true
}

/** 推进当前页流程图到指定节点；旧课件没有该接口时返回 false */
export function revealDiagramNode(frame: HTMLIFrameElement | null, id: string): boolean {
  const api = getCourseApi(frame)
  if (!api?.revealNode || !id) return false
  api.revealNode(id)
  return true
}

/** 重置当前页流程图到第 1 步；旧课件没有该接口时返回 false */
export function resetDiagram(frame: HTMLIFrameElement | null): boolean {
  const api = getCourseApi(frame)
  if (!api?.resetDiagram) return false
  api.resetDiagram()
  return true
}

/** 从同源课件文档读取每页的 data-segments；老课件返回空数组 */
export function readCoursePageSegments(frame: HTMLIFrameElement | null): PageSegmentPayload[][] {
  const doc = frame?.contentDocument
  if (!doc) return []
  return Array.from(doc.querySelectorAll('.page')).map((node) => {
    const raw = node.getAttribute('data-segments')
    if (!raw) return []
    try {
      const parsed: unknown = JSON.parse(raw)
      if (!Array.isArray(parsed)) return []
      return parsed.flatMap((row): PageSegmentPayload[] => {
        if (!row || typeof row !== 'object') return []
        const seg = row as Partial<PageSegmentPayload>
        return [{
          t: typeof seg.t === 'string' ? seg.t : '',
          a: typeof seg.a === 'string' ? seg.a : '',
          d: Number.isFinite(Number(seg.d)) ? Number(seg.d) : 0,
        }]
      })
    } catch (error) {
      console.error('课件分段数据解析失败', error)
      return []
    }
  })
}

/** 读取课件当前页/段播放状态；老课件或无接口时返回 null */
export function getCoursePlaybackState(frame: HTMLIFrameElement | null): CoursePlaybackState | null {
  const api = getCourseApi(frame)
  if (!api?.getState) return null
  try {
    const state = api.getState()
    if (!state || !Number.isFinite(state.page)) return null
    return state
  } catch (error) {
    console.error('读取课件播放状态失败', error)
    return null
  }
}

/** 仅在当前页跳段播放；老课件或接口不可用时返回 false */
export function playCourseSegment(frame: HTMLIFrameElement | null, seg: number): boolean {
  const api = getCourseApi(frame)
  if (!api?.playSegment || !Number.isFinite(seg)) return false
  try {
    return !!api.playSegment(Math.max(0, Math.trunc(seg)))
  } catch (error) {
    console.error('定位课件讲解段失败', error)
    return false
  }
}

/** 视频兜底源的倍速与音量 */
export function applyVideoSettings(
  video: HTMLVideoElement | null,
  settings: CourseSettings,
): void {
  if (!video) return
  video.playbackRate = settings.rate
  video.volume = clampVolume(settings.volume)
}
