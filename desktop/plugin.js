/**
 * email-plus — Hermes Desktop settings page
 *
 * Settings ▸ Plugins ▸ Email Plus：邮件模板管理、渲染设置、按任务覆盖、
 * 最近渲染记录和测试发信。数据全部来自同目录插件包的 dashboard/plugin_api.py
 * （/api/plugins/email-plus/*），界面只调 ctx.rest。
 *
 * 安装位置（桌面端本机）：<Hermes 数据目录>/desktop-plugins/email-plus/plugin.js
 * 插件包内副本：$HERMES_HOME/plugins/email-plus/desktop/plugin.js
 */

import {
  Button,
  SandboxedFrame,
  PALETTE_AREA,
  ROUTES_AREA,
  SIDEBAR_NAV_AREA,
  host
} from '@hermes/plugin-sdk'
import { useEffect, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'email-plus'
const ROUTE = '/email-plus'

const T = {
  text: 'var(--ui-text-primary, var(--foreground))',
  text2: 'var(--ui-text-secondary, var(--muted-foreground))',
  text3: 'var(--ui-text-tertiary, var(--muted-foreground))',
  border: 'var(--ui-stroke-secondary, var(--border))',
  panel: 'var(--ui-bg-secondary, var(--card))',
  accent: 'var(--ui-accent, var(--accent))'
}

const S = {
  page: {
    padding: '24px 28px',
    display: 'grid',
    gap: 16,
    alignContent: 'start',
    height: '100%',
    overflow: 'auto',
    color: T.text2,
    fontSize: 13
  },
  h1: { margin: 0, fontSize: 22, color: T.text },
  sub: { margin: 0, color: T.text3, fontSize: 12 },
  tabs: { display: 'flex', gap: 4, borderBottom: `1px solid ${T.border}`, paddingBottom: 0 },
  tab: active => ({
    padding: '6px 12px',
    fontSize: 13,
    cursor: 'pointer',
    background: 'transparent',
    border: 'none',
    borderBottom: active ? `2px solid ${T.accent}` : '2px solid transparent',
    color: active ? T.text : T.text3,
    fontWeight: active ? 600 : 400
  }),
  card: { border: `1px solid ${T.border}`, borderRadius: 8, padding: 14, background: 'transparent' },
  input: {
    background: 'transparent',
    color: T.text,
    border: `1px solid ${T.border}`,
    borderRadius: 4,
    padding: '5px 8px',
    fontSize: 13,
    fontFamily: 'inherit'
  },
  mono: { fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace", fontSize: 12, lineHeight: 1.5 },
  row: { display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' },
  table: { width: '100%', borderCollapse: 'collapse', fontSize: 12 },
  th: { textAlign: 'left', padding: '6px 8px', borderBottom: `1px solid ${T.border}`, color: T.text3, fontWeight: 600 },
  td: { padding: '6px 8px', borderBottom: `1px solid ${T.border}`, verticalAlign: 'top' }
}

function errText(e) {
  const m = e && e.message ? String(e.message) : String(e || '')
  return m.replace(/^Error:\s*/, '')
}

async function call(ctx, path, opts) {
  try {
    return await ctx.rest(path, opts)
  } catch (e) {
    throw new Error(errText(e))
  }
}

function notify(kind, message) {
  try {
    host.notify({ kind, message })
  } catch (e) {
    /* toast is best-effort */
  }
}

function downloadText(filename, text) {
  try {
    const blob = new Blob([text], { type: 'text/html;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 2000)
  } catch (e) {
    notify('error', '下载失败：' + errText(e))
  }
}

function MessageList({ title, items, tone }) {
  if (!items || !items.length) return null
  const color = tone === 'error' ? '#e5484d' : '#d9a400'
  return jsxs('div', {
    style: { display: 'grid', gap: 4 },
    children: [
      jsx('div', { style: { color, fontWeight: 600, fontSize: 12 }, children: title }),
      ...items.map((it, i) =>
        jsx('div', { style: { color, fontSize: 12 }, children: `${it.line ? '第 ' + it.line + ' 行：' : ''}${it.message}` }, i)
      )
    ]
  })
}

// ---------------------------------------------------------------------------
// 模板管理
// ---------------------------------------------------------------------------

function TemplatesTab({ ctx, templates, refreshTemplates, settings, onTestTemplate }) {
  const [selected, setSelected] = useState('')
  const [html, setHtml] = useState('')
  const [savedHtml, setSavedHtml] = useState('')
  const [origin, setOrigin] = useState('')
  const [userFile, setUserFile] = useState(false)
  const [status, setStatus] = useState('unknown')
  const [body, setBody] = useState('')
  const [width, setWidth] = useState('desktop')
  const [preview, setPreview] = useState({ html: '', error: '', warnings: [] })
  const [check, setCheck] = useState(null)
  const [busy, setBusy] = useState('')
  const [newName, setNewName] = useState('')
  const [confirmDelete, setConfirmDelete] = useState(false)
  const fileRef = useRef(null)

  useEffect(() => {
    if (selected || !templates.length) return
    const preferred = settings.template && templates.some(t => t.name === settings.template)
      ? settings.template
      : (templates.some(t => t.name === 'default') ? 'default' : templates[0].name)
    setSelected(preferred)
  }, [templates, settings, selected])

  useEffect(() => {
    if (!selected) return
    let cancelled = false
    ;(async () => {
      try {
        const item = await call(ctx, `/templates/${encodeURIComponent(selected)}`)
        if (cancelled) return
        setHtml(item.html || '')
        setSavedHtml(item.html || '')
        setOrigin(item.source || '')
        setCheck(null)
        setConfirmDelete(false)
      } catch (e) {
        if (!cancelled) notify('error', errText(e))
      }
    })()
    return () => { cancelled = true }
  }, [ctx, selected])

  useEffect(() => {
    const meta = templates.find(t => t.name === selected)
    setUserFile(Boolean(meta && meta.user_file))
  }, [templates, selected])

  useEffect(() => {
    if (!selected) return
    let cancelled = false
    const timer = setTimeout(async () => {
      try {
        const r = await call(ctx, `/templates/${encodeURIComponent(selected)}/preview`, {
          method: 'POST',
          body: { html, status, body }
        })
        if (!cancelled) setPreview(r || { html: '', error: '', warnings: [] })
      } catch (e) {
        if (!cancelled) setPreview({ html: '', error: errText(e), warnings: [] })
      }
    }, 450)
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [ctx, selected, html, status, body])

  const dirty = html !== savedHtml

  async function save() {
    if (!selected) return
    setBusy('save')
    try {
      const res = await call(ctx, `/templates/${encodeURIComponent(selected)}`, {
        method: 'PUT',
        body: { html }
      })
      setCheck({ errors: res.errors || [], warnings: res.warnings || [] })
      if (res.saved) {
        setSavedHtml(html)
        setOrigin('用户模板')
        setUserFile(true)
        notify('success', res.backup ? `模板已保存（旧版已备份：${res.backup}）` : '模板已保存')
        await refreshTemplates()
      } else {
        notify('error', '模板有错误，未保存')
      }
    } catch (e) {
      notify('error', errText(e))
    } finally {
      setBusy('')
    }
  }

  async function validate() {
    if (!selected) return
    setBusy('validate')
    try {
      const res = await call(ctx, '/templates/validate', {
        method: 'POST',
        body: { name: selected, html }
      })
      setCheck({ errors: res.errors || [], warnings: res.warnings || [] })
      if (!res.ok) {
        notify('error', (res.errors && res.errors[0] && res.errors[0].message) || '检查发现错误')
      } else if (res.warnings && res.warnings.length) {
        notify('info', '能渲染，但有提醒')
      } else {
        notify('success', '检查通过')
      }
    } catch (e) {
      notify('error', errText(e))
    } finally {
      setBusy('')
    }
  }

  async function removeTemplate() {
    if (!selected) return
    setBusy('delete')
    try {
      const res = await call(ctx, `/templates/${encodeURIComponent(selected)}`, { method: 'DELETE' })
      notify('success', `已删除用户模板 ${res.name}` + (res.backup ? `（备份：${res.backup}）` : ''))
      setConfirmDelete(false)
      await refreshTemplates()
      const next = templates.find(t => t.name !== selected)
      setSelected(next ? next.name : '')
    } catch (e) {
      notify('error', errText(e))
    } finally {
      setBusy('')
    }
  }

  async function createTemplate() {
    const name = String(newName || '').trim()
    if (!name) {
      notify('error', '先填新模板名')
      return
    }
    setBusy('create')
    try {
      const res = await call(ctx, '/templates', {
        method: 'POST',
        body: { name, base: selected || 'default' }
      })
      if (res.conflict) {
        notify('error', `同名模板 ${name} 已存在`)
        return
      }
      if (!res.saved) {
        setCheck({ errors: res.errors || [], warnings: res.warnings || [] })
        notify('error', (res.errors && res.errors[0] && res.errors[0].message) || '创建失败')
        return
      }
      notify('success', `已创建模板 ${name}`)
      setNewName('')
      await refreshTemplates()
      setSelected(res.name)
    } catch (e) {
      notify('error', errText(e))
    } finally {
      setBusy('')
    }
  }

  async function onPickFile(ev) {
    const file = ev.target.files && ev.target.files[0]
    ev.target.value = ''
    if (!file) return
    let text = ''
    try {
      text = await file.text()
    } catch (e) {
      notify('error', '读取文件失败：' + errText(e))
      return
    }
    await uploadFile(file.name, text, false)
  }

  async function uploadFile(filename, text, overwrite) {
    setBusy('upload')
    try {
      const res = await call(ctx, '/templates/upload', {
        method: 'POST',
        body: { filename, html: text, overwrite }
      })
      if (res.conflict) {
        if (overwrite) {
          notify('error', `同名模板 ${res.name} 已存在，未覆盖`)
          return
        }
        const replace = typeof window.confirm === 'function'
          ? window.confirm(`已有模板 ${res.name}（${res.existing_source || '已存在'}），要覆盖吗？`)
          : true
        if (!replace) return
        await uploadFile(filename, text, true)
        return
      }
      if (!res.saved) {
        setCheck({ errors: res.errors || [], warnings: res.warnings || [] })
        notify('error', (res.errors && res.errors[0] && res.errors[0].message) || '上传失败')
        return
      }
      notify('success', `已上传为模板 ${res.name}`)
      await refreshTemplates()
      setSelected(res.name)
    } catch (e) {
      notify('error', errText(e))
    } finally {
      setBusy('')
    }
  }

  const meta = templates.find(t => t.name === selected)
  const previewSrc = preview.html
    ? 'data:text/html;charset=utf-8,' + encodeURIComponent(preview.html)
    : ''

  return jsxs('div', {
    style: { display: 'grid', gridTemplateColumns: '200px minmax(320px, 1fr) minmax(320px, 1.2fr)', gap: 14, alignItems: 'start' },
    children: [
      // ---- 左侧：模板列表 + 新建/上传 ----
      jsxs('div', {
        style: { ...S.card, display: 'grid', gap: 8 },
        children: [
          jsx('div', { style: { fontWeight: 600, color: T.text }, children: '模板列表' }),
          jsxs('div', {
            style: { display: 'grid', gap: 4, maxHeight: '46vh', overflow: 'auto' },
            children: templates.length
              ? templates.map(t =>
                  jsxs('button', {
                    type: 'button',
                    onClick: () => setSelected(t.name),
                    style: {
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      gap: 6,
                      textAlign: 'left',
                      padding: '6px 8px',
                      borderRadius: 4,
                      cursor: 'pointer',
                      border: `1px solid ${t.name === selected ? T.accent : 'transparent'}`,
                      background: t.name === selected ? 'var(--ui-bg-hover, rgba(127,127,127,0.12))' : 'transparent',
                      color: T.text,
                      fontSize: 13
                    },
                    children: [
                      jsx('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: t.name }),
                      jsx('span', {
                        style: { fontSize: 11, color: T.text3, whiteSpace: 'nowrap' },
                        children: t.user_file ? (t.builtin ? '用户·覆盖' : '用户') : t.source
                      })
                    ]
                  }, t.name)
                )
              : jsx('div', { style: { color: T.text3, fontSize: 12 }, children: '没有模板' })
          }),
          jsxs('div', { style: { display: 'grid', gap: 6, paddingTop: 6, borderTop: `1px solid ${T.border}` }, children: [
            jsx('input', {
              style: S.input,
              placeholder: '新模板名（如 brand）',
              value: newName,
              onChange: e => setNewName(e.target.value),
              spellCheck: false
            }),
            jsxs('div', { style: { ...S.row }, children: [
              jsx(Button, { size: 'sm', onClick: createTemplate, disabled: busy === 'create', children: '从当前复制新建' }),
              jsx(Button, { size: 'sm', variant: 'secondary', onClick: () => fileRef.current && fileRef.current.click(), disabled: busy === 'upload', children: '上传 HTML' }),
              jsx('input', { ref: fileRef, type: 'file', accept: '.html,.htm,text/html', style: { display: 'none' }, onChange: onPickFile })
            ] }),
            jsx('div', { style: { fontSize: 11, color: T.text3 }, children: '新模板会复制当前选中的模板；上传只写用户模板目录' })
          ] })
        ]
      }),

      // ---- 中间：模板源码编辑 ----
      jsxs('div', {
        style: { ...S.card, display: 'grid', gap: 8 },
        children: [
          jsxs('div', { style: { ...S.row, justifyContent: 'space-between' }, children: [
            jsxs('div', { style: { ...S.row }, children: [
              jsx('span', { style: { fontWeight: 600, color: T.text, fontSize: 14 }, children: selected || '未选择模板' }),
              jsx('span', { style: { fontSize: 11, color: T.text3 }, children: origin ? `来源：${origin}` : '' }),
              dirty ? jsx('span', { style: { fontSize: 11, color: '#d9a400' }, children: '有未保存改动' }) : null
            ] }),
            jsxs('div', { style: { ...S.row }, children: [
              jsx(Button, { size: 'sm', onClick: save, disabled: !selected || busy === 'save', children: busy === 'save' ? '保存中…' : '保存' }),
              jsx(Button, { size: 'sm', variant: 'secondary', onClick: validate, disabled: !selected || busy === 'validate', children: '检查' }),
              jsx(Button, { size: 'sm', variant: 'ghost', onClick: () => downloadText(`${selected}.html`, html), disabled: !selected, children: '下载' }),
              userFile
                ? (confirmDelete
                    ? jsx(Button, { size: 'sm', variant: 'secondary', onClick: removeTemplate, disabled: busy === 'delete', children: '确认删除' })
                    : jsx(Button, { size: 'sm', variant: 'ghost', onClick: () => setConfirmDelete(true), children: '删除用户模板' }))
                : null,
              jsx(Button, { size: 'sm', variant: 'ghost', onClick: () => onTestTemplate(selected), disabled: !selected, children: '去测试发信' })
            ] })
          ] }),
          jsx('textarea', {
            value: html,
            onChange: e => setHtml(e.target.value),
            spellCheck: false,
            style: { ...S.input, ...S.mono, width: '100%', minHeight: '52vh', resize: 'vertical', boxSizing: 'border-box' }
          }),
          check
            ? jsxs('div', { style: { display: 'grid', gap: 6 }, children: [
                jsx(MessageList, { title: '错误', items: check.errors, tone: 'error' }),
                jsx(MessageList, { title: '提醒', items: check.warnings, tone: 'warn' }),
                (!check.errors || !check.errors.length) && (!check.warnings || !check.warnings.length)
                  ? jsx('div', { style: { color: '#3a9d5d', fontSize: 12 }, children: '检查通过，没有发现问题。' })
                  : null
              ] })
            : null
        ]
      }),

      // ---- 右侧：预览 ----
      jsxs('div', {
        style: { ...S.card, display: 'grid', gap: 8 },
        children: [
          jsxs('div', { style: { ...S.row, justifyContent: 'space-between' }, children: [
            jsx('span', { style: { fontWeight: 600, color: T.text }, children: '预览' }),
            jsxs('div', { style: { ...S.row }, children: [
              jsxs('select', {
                style: S.input,
                value: status,
                onChange: e => setStatus(e.target.value),
                children: [
                  jsx('option', { value: 'unknown', children: '普通通知' }),
                  jsx('option', { value: 'success', children: '任务成功' }),
                  jsx('option', { value: 'failed', children: '任务失败' })
                ]
              }),
              jsxs('select', {
                style: S.input,
                value: width,
                onChange: e => setWidth(e.target.value),
                children: [
                  jsx('option', { value: 'desktop', children: '桌面宽度' }),
                  jsx('option', { value: 'phone', children: '手机宽度' })
                ]
              })
            ] })
          ] }),
          jsx('textarea', {
            value: body,
            onChange: e => setBody(e.target.value),
            placeholder: '预览正文（Markdown，留空用样例正文）',
            spellCheck: false,
            style: { ...S.input, ...S.mono, width: '100%', minHeight: 64, resize: 'vertical', boxSizing: 'border-box' }
          }),
          preview.error
            ? jsx('div', { style: { color: '#e5484d', fontSize: 12 }, children: preview.error })
            : null,
          jsx(MessageList, { title: '提醒', items: preview.warnings, tone: 'warn' }),
          jsx('div', {
            style: { display: 'flex', justifyContent: 'center', overflow: 'auto', maxHeight: '62vh', background: 'var(--ui-bg-primary, transparent)', borderRadius: 6 },
            children: previewSrc
              ? jsx('div', {
                  style: { width: width === 'phone' ? 390 : '100%', transition: 'width 120ms' },
                  children: jsx(SandboxedFrame, {
                    src: previewSrc,
                    title: '邮件模板预览',
                    style: { width: '100%', height: '60vh', border: `1px solid ${T.border}`, borderRadius: 6, background: '#ffffff' }
                  })
                })
              : jsx('div', { style: { color: T.text3, fontSize: 12, padding: 24 }, children: dirty ? '改动预览准备中…' : '选择模板后显示预览' })
          }),
          jsx('div', { style: { fontSize: 11, color: T.text3 }, children: '预览按真实渲染流程生成；编辑时自动刷新。邮件客户端差异以实收邮件为准。' })
        ]
      })
    ]
  })
}

// ---------------------------------------------------------------------------
// 渲染设置
// ---------------------------------------------------------------------------

function SettingsTab({ ctx, fields, settings, defaults, templates, onSaved }) {
  const [draft, setDraft] = useState({})
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    setDraft({ ...settings })
  }, [settings])

  const groups = []
  for (const f of fields || []) {
    const last = groups[groups.length - 1]
    if (last && last.name === f.group) last.items.push(f)
    else groups.push({ name: f.group || '其他', items: [f] })
  }

  function setValue(key, value) {
    setDraft(d => ({ ...d, [key]: value }))
  }

  async function save(values) {
    setBusy(true)
    try {
      const res = await call(ctx, '/settings', { method: 'PUT', body: { settings: values } })
      onSaved(res.settings)
      notify('success', '设置已保存，下一封邮件生效')
    } catch (e) {
      notify('error', errText(e))
    } finally {
      setBusy(false)
    }
  }

  function resetAll() {
    const values = {}
    for (const key of Object.keys(defaults || {})) values[key] = defaults[key]
    save(values)
  }

  return jsxs('div', {
    style: { display: 'grid', gap: 12, maxWidth: 860 },
    children: [
      jsx('div', { style: { fontSize: 12, color: T.text3 }, children: '设置在发送下一封邮件时自动生效，不用重启服务。留空或恢复默认会从配置文件移除该项。' }),
      ...groups.map(group =>
        jsxs('div', {
          style: { ...S.card, display: 'grid', gap: 10 },
          children: [
            jsx('div', { style: { fontWeight: 600, color: T.text }, children: group.name }),
            ...group.items.map(f => {
              const value = draft[f.key] !== undefined ? draft[f.key] : (defaults[f.key] ?? '')
              let control
              if (f.type === 'template') {
                control = jsxs('select', {
                  style: { ...S.input, minWidth: 240 },
                  value: value || '',
                  onChange: e => setValue(f.key, e.target.value),
                  children: [
                    jsx('option', { value: '', children: '自动（按状态选默认模板）' }),
                    ...(templates || []).map(t => jsx('option', { value: t.name, children: `${t.name}（${t.source}）` }, t.name))
                  ]
                })
              } else if (f.type === 'int') {
                control = jsx('input', {
                  type: 'number',
                  min: f.min,
                  max: f.max,
                  style: { ...S.input, width: 120 },
                  value: value,
                  onChange: e => setValue(f.key, e.target.value)
                })
              } else {
                control = jsx('input', {
                  style: { ...S.input, width: 420, maxWidth: '100%' },
                  value: value,
                  onChange: e => setValue(f.key, e.target.value),
                  spellCheck: false
                })
              }
              return jsxs('div', {
                style: { display: 'grid', gap: 3 },
                children: [
                  jsxs('div', { style: { ...S.row }, children: [
                    jsx('span', { style: { color: T.text, minWidth: 150 }, children: f.label }),
                    control
                  ] }),
                  jsxs('div', { style: { fontSize: 11, color: T.text3 }, children: [
                    f.hint || '',
                    ' ',
                    jsx('code', { style: { fontSize: 11 }, children: f.key })
                  ] })
                ]
              }, f.key)
            })
          ]
        }, group.name)
      ),
      jsxs('div', { style: { ...S.row }, children: [
        jsx(Button, { onClick: () => save(draft), disabled: busy, children: busy ? '保存中…' : '保存设置' }),
        jsx(Button, { variant: 'secondary', onClick: resetAll, disabled: busy, children: '全部恢复默认' })
      ] })
    ]
  })
}

// ---------------------------------------------------------------------------
// 按任务覆盖
// ---------------------------------------------------------------------------

function JobsTab({ ctx, templates }) {
  const [jobs, setJobs] = useState([])
  const [drafts, setDrafts] = useState({})
  const [busyId, setBusyId] = useState('')
  const [loading, setLoading] = useState(false)

  async function load() {
    setLoading(true)
    try {
      const res = await call(ctx, '/cron-jobs')
      const rows = res.jobs || []
      setJobs(rows)
      const next = {}
      for (const j of rows) {
        next[j.id] = { subject: j.email_subject || '', template: j.email_template || '' }
      }
      setDrafts(next)
    } catch (e) {
      notify('error', errText(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [ctx])

  function setDraft(id, key, value) {
    setDrafts(d => ({ ...d, [id]: { ...(d[id] || { subject: '', template: '' }), [key]: value } }))
  }

  async function save(job) {
    const d = drafts[job.id] || { subject: '', template: '' }
    setBusyId(job.id)
    try {
      await call(ctx, `/cron-jobs/${encodeURIComponent(job.id)}`, {
        method: 'PUT',
        body: { email_subject: d.subject || '', email_template: d.template || '' }
      })
      notify('success', `已保存「${job.name || job.id}」的邮件覆盖设置`)
      await load()
    } catch (e) {
      notify('error', errText(e))
    } finally {
      setBusyId('')
    }
  }

  const options = ['', ...(templates || []).map(t => t.name)]

  return jsxs('div', {
    style: { display: 'grid', gap: 10 },
    children: [
      jsxs('div', { style: { ...S.row, justifyContent: 'space-between' }, children: [
        jsx('div', { style: { fontSize: 12, color: T.text3 }, children: '给单个定时任务指定邮件模板或标题；留空跟随全局设置。标题可用 {name}、{id}、{date}、{icon} 占位符。' }),
        jsx(Button, { size: 'sm', variant: 'secondary', onClick: load, disabled: loading, children: loading ? '刷新中…' : '刷新' })
      ] }),
      jsx('div', { style: S.card, children: jsxs('table', {
        style: S.table,
        children: [
          jsx('thead', { children: jsxs('tr', { children: [
            jsx('th', { style: S.th, children: '任务' }),
            jsx('th', { style: S.th, children: '排期' }),
            jsx('th', { style: S.th, children: '模板' }),
            jsx('th', { style: S.th, children: '标题模板' }),
            jsx('th', { style: S.th, children: '' })
          ] }) }),
          jsx('tbody', { children: jobs.map(job => {
            const d = drafts[job.id] || { subject: '', template: '' }
            return jsxs('tr', { children: [
              jsxs('td', { style: { ...S.td, color: T.text }, children: [
                jsx('div', { children: job.name || job.id }),
                jsxs('div', { style: { fontSize: 11, color: T.text3 }, children: [job.state === 'scheduled' ? '' : job.state + ' · ', job.id] })
              ] }),
              jsx('td', { style: { ...S.td, color: T.text2 }, children: job.schedule || '' }),
              jsx('td', { style: S.td, children: jsx('select', {
                style: { ...S.input, maxWidth: 180 },
                value: d.template || '',
                onChange: e => setDraft(job.id, 'template', e.target.value),
                children: options.map(name =>
                  jsx('option', { value: name, children: name ? name : '跟随全局' }, name || '__global')
                )
              }) }),
              jsx('td', { style: S.td, children: jsx('input', {
                style: { ...S.input, width: 240, boxSizing: 'border-box' },
                value: d.subject || '',
                placeholder: '留空用全局标题模板',
                onChange: e => setDraft(job.id, 'subject', e.target.value),
                spellCheck: false
              }) }),
              jsx('td', { style: S.td, children: jsx(Button, {
                size: 'sm',
                onClick: () => save(job),
                disabled: busyId === job.id,
                children: busyId === job.id ? '保存中…' : '保存'
              }) })
            ] }, job.id)
          }) })
        ]
      }) })
    ]
  })
}

// ---------------------------------------------------------------------------
// 最近渲染记录
// ---------------------------------------------------------------------------

function RendersTab({ ctx }) {
  const [records, setRecords] = useState([])
  const [loading, setLoading] = useState(false)

  async function load() {
    setLoading(true)
    try {
      const res = await call(ctx, '/renders')
      setRecords(res.records || [])
    } catch (e) {
      notify('error', errText(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [ctx])

  return jsxs('div', {
    style: { display: 'grid', gap: 10 },
    children: [
      jsxs('div', { style: { ...S.row, justifyContent: 'space-between' }, children: [
        jsx('div', { style: { fontSize: 12, color: T.text3 }, children: '最近 50 次外发邮件的渲染记录；退回内置样式时会记下原因。' }),
        jsx(Button, { size: 'sm', variant: 'secondary', onClick: load, disabled: loading, children: loading ? '刷新中…' : '刷新' })
      ] }),
      jsx('div', { style: S.card, children: records.length
        ? jsxs('table', {
            style: S.table,
            children: [
              jsx('thead', { children: jsxs('tr', { children: [
                jsx('th', { style: S.th, children: '时间' }),
                jsx('th', { style: S.th, children: '主题' }),
                jsx('th', { style: S.th, children: '模板' }),
                jsx('th', { style: S.th, children: '状态' }),
                jsx('th', { style: S.th, children: '结果' })
              ] }) }),
              jsx('tbody', { children: records.map((r, i) => jsxs('tr', { children: [
                jsx('td', { style: { ...S.td, whiteSpace: 'nowrap', color: T.text2 }, children: r.ts || '' }),
                jsx('td', { style: { ...S.td, color: T.text, wordBreak: 'break-all' }, children: r.subject || '（无主题）' }),
                jsxs('td', { style: { ...S.td, color: T.text2 }, children: [
                  jsx('div', { children: r.used || '（未用模板）' }),
                  r.source ? jsx('div', { style: { fontSize: 11, color: T.text3 }, children: r.source }) : null,
                  r.requested && r.requested !== (r.used || '').replace(/\.html$/, '')
                    ? jsx('div', { style: { fontSize: 11, color: T.text3 }, children: `指定：${r.requested}` })
                    : null
                ] }),
                jsx('td', { style: { ...S.td, color: T.text2 }, children: r.status === 'success' ? '成功' : (r.status === 'failed' ? '失败' : '普通') }),
                jsx('td', { style: { ...S.td, color: r.ok ? '#3a9d5d' : '#e5484d' }, children: r.ok ? '已用模板' : `退回内置：${r.error || ''}` })
              ] }, i)) })
            ]
          })
        : jsx('div', { style: { color: T.text3, fontSize: 12 }, children: '还没有渲染记录' }) })
    ]
  })
}

// ---------------------------------------------------------------------------
// 测试发信
// ---------------------------------------------------------------------------

function TestTab({ ctx, templates, initialTemplate }) {
  const [to, setTo] = useState('')
  const [subject, setSubject] = useState('[Hermes] 模板测试')
  const [template, setTemplate] = useState(initialTemplate || '')
  const [status, setStatus] = useState('unknown')
  const [body, setBody] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState(null)

  useEffect(() => {
    if (initialTemplate) setTemplate(initialTemplate)
  }, [initialTemplate])

  async function send() {
    setBusy(true)
    setResult(null)
    try {
      const res = await call(ctx, '/test-send', {
        method: 'POST',
        body: { to, subject, template, status, body }
      })
      setResult(res)
      if (res.ok) notify('success', `测试信已发给 ${res.to}`)
      else notify('error', res.error || '发送失败')
    } catch (e) {
      setResult({ ok: false, error: errText(e) })
      notify('error', errText(e))
    } finally {
      setBusy(false)
    }
  }

  return jsxs('div', {
    style: { ...S.card, display: 'grid', gap: 10, maxWidth: 760 },
    children: [
      jsx('div', { style: { fontWeight: 600, color: T.text }, children: '发一封真实测试邮件' }),
      jsx('div', { style: { fontSize: 12, color: T.text3 }, children: '用当前模板和设置实际发信，检查邮箱客户端里的效果。收件人留空发给自己。' }),
      jsxs('div', { style: { ...S.row }, children: [
        jsx('span', { style: { minWidth: 90, color: T.text }, children: '收件人' }),
        jsx('input', { style: { ...S.input, width: 320 }, value: to, placeholder: '留空发给自己', onChange: e => setTo(e.target.value), spellCheck: false })
      ] }),
      jsxs('div', { style: { ...S.row }, children: [
        jsx('span', { style: { minWidth: 90, color: T.text }, children: '主题' }),
        jsx('input', { style: { ...S.input, width: 420, maxWidth: '100%' }, value: subject, onChange: e => setSubject(e.target.value), spellCheck: false })
      ] }),
      jsxs('div', { style: { ...S.row }, children: [
        jsx('span', { style: { minWidth: 90, color: T.text }, children: '模板' }),
        jsxs('select', {
          style: S.input,
          value: template,
          onChange: e => setTemplate(e.target.value),
          children: [
            jsx('option', { value: '', children: '按设置/状态自动选' }),
            ...(templates || []).map(t => jsx('option', { value: t.name, children: t.name }, t.name))
          ]
        }),
        jsxs('select', {
          style: S.input,
          value: status,
          onChange: e => setStatus(e.target.value),
          children: [
            jsx('option', { value: 'unknown', children: '普通通知' }),
            jsx('option', { value: 'success', children: '任务成功' }),
            jsx('option', { value: 'failed', children: '任务失败' })
          ]
        })
      ] }),
      jsxs('div', { style: { display: 'grid', gap: 4 }, children: [
        jsx('span', { style: { color: T.text }, children: '正文（Markdown，留空用样例）' }),
        jsx('textarea', {
          style: { ...S.input, ...S.mono, width: '100%', minHeight: 110, boxSizing: 'border-box' },
          value: body,
          onChange: e => setBody(e.target.value),
          spellCheck: false
        })
      ] }),
      jsxs('div', { style: { ...S.row }, children: [
        jsx(Button, { onClick: send, disabled: busy, children: busy ? '发送中…' : '发送测试信' })
      ] }),
      result
        ? jsx('div', {
            style: { fontSize: 12, color: result.ok ? '#3a9d5d' : '#e5484d' },
            children: result.ok ? `已发送到 ${result.to}（主题：${result.subject}）` : `发送失败：${result.error || ''}`
          })
        : null
    ]
  })
}

// ---------------------------------------------------------------------------
// 页面
// ---------------------------------------------------------------------------

function Page({ ctx }) {
  const [tab, setTab] = useState('templates')
  const [settingsData, setSettingsData] = useState({ settings: {}, defaults: {}, fields: [] })
  const [templates, setTemplates] = useState([])
  const [loaded, setLoaded] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [testTemplate, setTestTemplate] = useState('')

  async function refreshTemplates() {
    try {
      const res = await call(ctx, '/templates')
      setTemplates(res.templates || [])
    } catch (e) {
      notify('error', errText(e))
    }
  }

  async function loadAll() {
    setLoadError('')
    try {
      const res = await call(ctx, '/settings')
      setSettingsData(res || { settings: {}, defaults: {}, fields: [] })
      await refreshTemplates()
      setLoaded(true)
    } catch (e) {
      setLoadError(errText(e))
    }
  }

  useEffect(() => { loadAll() }, [ctx])

  function onSettingsSaved(next) {
    setSettingsData(d => ({ ...d, settings: next || {} }))
  }

  function goTest(name) {
    setTestTemplate(name || '')
    setTab('test')
  }

  const tabs = [
    ['templates', '模板'],
    ['settings', '渲染设置'],
    ['jobs', '定时任务'],
    ['renders', '最近渲染'],
    ['test', '测试发信']
  ]

  return jsxs('div', {
    style: S.page,
    children: [
      jsxs('div', { style: { display: 'grid', gap: 4 }, children: [
        jsx('h1', { style: S.h1, children: 'Email Plus' }),
        jsx('p', { style: S.sub, children: '管理外发邮件的 HTML 模板、标题与页脚文案；改动即时生效，不用重启服务。' })
      ] }),
      jsx('div', { style: S.tabs, children: tabs.map(([id, label]) =>
        jsx('button', {
          type: 'button',
          style: S.tab(tab === id),
          onClick: () => setTab(id),
          children: label
        }, id)
      ) }),
      loadError
        ? jsxs('div', { style: { ...S.card, display: 'grid', gap: 8 }, children: [
            jsx('div', { style: { color: '#e5484d' }, children: `后台接口读不到：${loadError}` }),
            jsx('div', { style: { fontSize: 12, color: T.text3 }, children: '确认后端已启用 email-plus 插件并已重载网关；点重试再读一次。' }),
            jsx(Button, { size: 'sm', onClick: loadAll, children: '重试' })
          ] })
        : null,
      !loaded && !loadError
        ? jsx('div', { style: { color: T.text3 }, children: '读取中…' })
        : null,
      loaded && tab === 'templates'
        ? jsx(TemplatesTab, {
            ctx,
            templates,
            refreshTemplates,
            settings: settingsData.settings || {},
            onTestTemplate: goTest
          })
        : null,
      loaded && tab === 'settings'
        ? jsx(SettingsTab, {
            ctx,
            fields: settingsData.fields || [],
            settings: settingsData.settings || {},
            defaults: settingsData.defaults || {},
            templates,
            onSaved: onSettingsSaved
          })
        : null,
      loaded && tab === 'jobs' ? jsx(JobsTab, { ctx, templates }) : null,
      loaded && tab === 'renders' ? jsx(RendersTab, { ctx }) : null,
      loaded && tab === 'test' ? jsx(TestTab, { ctx, templates, initialTemplate: testTemplate }) : null
    ]
  })
}

export default {
  id: ID,
  name: 'Email Plus',
  register(ctx) {
    if (typeof ctx.registerSettingsPage === 'function') {
      ctx.registerSettingsPage({
        id: 'settings',
        title: 'Email Plus',
        icon: 'mail',
        order: 40,
        render: () => jsx(Page, { ctx })
      })
    }
    ctx.register({
      id: 'page',
      area: ROUTES_AREA,
      data: { path: ROUTE },
      render: () => jsx(Page, { ctx })
    })
    ctx.register({
      id: 'nav',
      area: SIDEBAR_NAV_AREA,
      data: { path: ROUTE, label: 'Email Plus', codicon: 'mail' }
    })
    ctx.register({
      id: 'palette-open',
      area: PALETTE_AREA,
      data: {
        id: `${ID}-settings`,
        label: 'Email Plus：模板与邮件设置',
        keywords: ['email-plus', 'email', 'template', '邮件', '模板', '设置'],
        run: () => host.navigate(ROUTE)
      }
    })
  }
}
