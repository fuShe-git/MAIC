import { API_BASE, fetchBlob, fetchJson } from './http'
import type { SseSignal } from './http'

/** videos 目录中的一份生成课件（由后端扫描落盘文件得到） */
export interface GeneratedCourse {
  /** 文件名去掉扩展名；进行中任务用 taskId 作为稳定 id */
  id: string
  /** 落盘文件名（含 .html）；进行中任务为空串 */
  fileName: string
  /** 课件标题；进行中任务取任务主题 */
  topic: string
  /** 用户自定义备注名；空串表示未改名，展示时回退 topic */
  remark?: string
  /** 生成时上传 OSS 的首屏封面；空串表示旧课件，无封面占位 */
  coverUrl?: string
  /** 文件修改时间 / 任务创建时间（ISO 字符串） */
  createdAt: string
  /** 文件字节数；进行中任务为 0 */
  size: number
  /** course=已完成课件；task=进行中/已停止的生成记录 */
  kind?: 'course' | 'task'
  taskId?: string
  status?: string
  stage?: string
  error?: string
}

export interface GeneratedListResponse {
  total: number
  items: GeneratedCourse[]
}

/** 列出 videos 目录下所有生成的课件（倒序） */
export function listGeneratedFiles(signal?: SseSignal): Promise<GeneratedListResponse> {
  return fetchJson<GeneratedListResponse>(`${API_BASE}/generated/files`, { signal })
}

/** 修改课件备注名（落库）；传空串表示恢复课件自带标题 */
export function renameGeneratedFile(
  fileName: string,
  name: string,
): Promise<{ id: string; remark: string }> {
  return fetchJson<{ id: string; remark: string }>(
    `${API_BASE}/generated/files/${encodeURIComponent(fileName)}`,
    { method: 'PATCH', body: JSON.stringify({ name }) },
  )
}

/** 删除一份课件：后端会同时清掉 HTML 文件、封面缓存与资产库记录 */
export function deleteGeneratedFile(fileName: string): Promise<{ deleted: boolean }> {
  return fetchJson<{ deleted: boolean }>(
    `${API_BASE}/generated/files/${encodeURIComponent(fileName)}`,
    { method: 'DELETE' },
  )
}

/** 修改待审核/已停止生成任务的备注名（与课件备注共用一套存储） */
export function renameGeneratedTask(
  taskId: string,
  name: string,
): Promise<{ id: string; remark: string }> {
  return fetchJson<{ id: string; remark: string }>(
    `${API_BASE}/generated/tasks/${encodeURIComponent(taskId)}`,
    { method: 'PATCH', body: JSON.stringify({ name }) },
  )
}

/** 删除待审核/已停止的生成任务记录 */
export function deleteGeneratedTask(taskId: string): Promise<{ deleted: boolean }> {
  return fetchJson<{ deleted: boolean }>(
    `${API_BASE}/generated/tasks/${encodeURIComponent(taskId)}`,
    { method: 'DELETE' },
  )
}

/** 课件 HTML 的同源访问地址；同源才能让播放器读取 iframe 内部文档 */
export function generatedHtmlUrl(fileName: string): string {
  return `${API_BASE}/generated/files/${encodeURIComponent(fileName)}/html`
}

/** 导出课件为图片版 PPTX：后端逐页渲染后返回文件 Blob */
export function exportGeneratedPptx(fileName: string): Promise<Blob> {
  return fetchBlob(`${API_BASE}/generated/files/${encodeURIComponent(fileName)}/pptx`)
}
