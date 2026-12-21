# email-plus

给 Hermes 的定时任务邮件设置真正的邮件标题和状态图标，支持 Agent 主动发信时自定义标题与版式；外发正文用模板渲染成 HTML，网址和 `hermes://` 深链直接可点。收信、回复、授权、附件和 TLS 全部沿用内置 Email 平台适配器。

## 作用

- 定时任务投递到邮箱时，标题取任务名，默认格式 `[Hermes] ✅ 任务名`（失败是 `[Hermes] ❌ 任务名`）。
- 状态图标由定时投递正文推断：`⚠️ Cron ... failed`、`⛔ Cron ... did not run` 算失败，其余定时投递算成功；非定时邮件不带图标。
- 外发邮件同时携带纯文本版和 HTML 版（`multipart/alternative`，带附件时套在 `multipart/mixed` 里）；HTML 版由模板渲染，正文里的 Markdown（标题、表格、列表、代码块、粗体）会真正排版，网址和 `hermes://` 链接可点击，纯文本客户端仍读到原文。
- 正文里直接写的网址在 HTML 版里只显示短文字，不铺整条地址：`hermes://` 深链显示「点此打开预填对话」；http(s) 链接显示解码后的文件名（如 `体检报告.html`，超过 28 字截断）；其余显示「打开链接」。同一封邮件里短文字重复时自动加序号（`打开链接 1`、`打开链接 2`）。已写成 Markdown 短链接 `[文字](网址)` 的保持原文字，代码块和行内代码里的网址不动；纯文本版仍保留完整网址。
- 这类定时邮件作为新会话发出：不带 `Re:` 前缀，也不带 `In-Reply-To`/`References` 线程头。
- 定时任务带的图片/文件附件仍按原平台拆成单独邮件发送，但沿用正文邮件的标题、状态与模板，并挂在正文邮件的线程下面；定时任务里没有正文、只发附件时也能取到任务标题。附件的 MIME 类型按扩展名推断（不再一律 `application/octet-stream`），中文文件名用 RFC 2231 编码。
- 最近主题缓存只在带定时投递标记（`metadata` 里有 `notify` 或 `job_id`）时启用，避免同一收件地址三分钟内的其他邮件误用定时标题。
- 任意外发邮件（含 `hermes send --to email:...`、邮件回复）可在正文开头写 `[[subject: 标题]]` 和/或 `[[template: 模板名]]`，各占一行；标记行从正文移除。标题标记作为新会话发出，模板标记指定用哪套版式。
- `hermes send` 等主动发信带 `MEDIA:` 附件时，正文和附件合并成一封邮件发出，共用自定义标题与模板。
- 普通回复邮件保持原样（`Re: <原主题>` 加线程头），正文同样套默认模板。插件启用时会向会话提示里加标记与模板用法说明。
- 渲染出任何问题时（模板缺失、语法错、Markdown 或 Jinja2 不可用）退回内置单一样式，邮件照发。

## 标题来源与优先级

1. 正文开头的 `[[subject: 标题]]` 标记（大小写、空格容错），优先级最高；
2. 定时任务记录里的 `email_subject` 字段（在 `$HERMES_HOME/cron/jobs.json` 该任务对象里手动加，支持占位符）；
3. 全局模板，默认 `[Hermes] {icon} {name}`；
4. 以上都没有时回落到内置行为。

模板占位符：`{name}` 任务名、`{id}` 任务编号、`{date}` 当天日期（Hermes 时区的 `YYYY-MM-DD`）、`{icon}` 状态图标。自定义模板没写 `{icon}` 时，图标自动加在标题最前面；没有状态（非定时邮件）时 `{icon}` 为空。
全局模板改法：`config.yaml` 的 `plugins.entries.email-plus.settings.subject_template`。

## 正文模板

- 模板目录：`$HERMES_HOME/email-templates/<名字>.html`（本机即 `/opt/data/email-templates/`）；插件自带后备模板在 `templates/`：`default.html`、`job-success.html`、`job-failed.html`。同名时用户目录优先。
- 选模板顺序：正文开头 `[[template: 名字]]` → 任务的 `email_template` 字段 → 插件设置 `template` → 按状态自动选（成功 `job-success`、失败 `job-failed`、其余 `default`）→ 内置单一样式兜底。
- 模板语法：Jinja2（沙箱 + 自动转义）；正文先转 Markdown 再经白名单消毒和内联样式注入，只有白名单标签和 `http`/`https`/`mailto`/`hermes` 链接能留下。
- 可用变量：`content`（正文 HTML）、`content_text`、`subject`、`title`（任务成功/任务失败/通知）、`status`、`icon`、`job_name`/`name`、`job_id`、`date`、`datetime`、`time`、`template_name`、`footer_text`（页脚署名，来自设置项 `footer_text`；自带模板的页脚用它）。
- 定时邮件的页头、页脚（`Cronjob Response:` 与「To stop or manage this job」）不进 HTML 正文，由模板展示任务名与时间；纯文本版保持原样。
- 插件设置项（都在 `plugins.entries.email-plus.settings` 下）：`subject_template`、`template`（全局默认模板名）、`template_dir`（额外模板目录）、`success_icon`、`failed_icon`、`success_title`、`failed_title`、`default_title`、`link_prompt_label`、`link_default_label`、`link_label_max`、`footer_text`。设置在每次发信时重新读取，保存后下一封邮件生效，不用重载插件；值等于默认值时对应键会从配置里移除。
- 作者指南与预览脚本：技能 `email-templates`。

## 桌面端配置页

插件包带一个桌面端页面（`desktop/plugin.js`）和一个后台接口（`dashboard/plugin_api.py`，挂载在 `/api/plugins/email-plus/`）：

- 入口：Hermes 桌面应用侧栏「Email Plus」，或 设置 ▸ 插件 ▸ Email Plus；命令面板搜「Email Plus」也能打开。
- 模板：列表（用户模板 / 内置模板 / 额外目录，标明是否覆盖内置）、从当前模板复制新建、上传 HTML、在线编辑、保存（旧版自动备份到 `$HERMES_HOME/backups/email-templates-<名字>.html.bak-<日期>`）、下载、删除用户模板（先备份）、语法与规范检查（Jinja2 语法错误定位行号；提醒 `<style>` 块、脚本、外部资源、缺少 `{{ content }}`）、三状态预览（普通 / 成功 / 失败，桌面宽度与手机宽度切换，编辑时自动刷新）。
- 渲染设置：上列全部设置项的表单，保存后热生效，可一键恢复默认。
- 定时任务：列出全部任务，逐个设置 `email_template`（留空跟随全局）与 `email_subject`（留空用全局标题模板），写回 `$HERMES_HOME/cron/jobs.json`。
- 最近渲染：最近 50 次外发的记录（时间、主题、所用模板与来源、是否退回内置样式及原因），存放在 `$HERMES_HOME/plugin-data/email-plus/render-log.json`。
- 测试发信：填写收件人（留空发给自己）、主题、模板、状态和正文，按真实渲染路径发一封测试邮件。

后台接口（都需要 Hermes 桌面端的登录态，由 `ctx.rest` 自动带上）：`GET/PUT /settings`、`GET/POST/PUT/DELETE /templates`、`POST /templates/upload`、`POST /templates/validate`、`POST /templates/{name}/preview`、`POST /test-send`、`GET /cron-jobs`、`PUT /cron-jobs/{job_id}`、`GET /renders`、`GET /health`。

部署说明：

- 桌面端连接远端后端时，`desktop/plugin.js` 不会自动同步，要手动放到桌面机 `<Hermes 数据目录>/desktop-plugins/email-plus/plugin.js`（Windows 即 `C:\Users\<用户>\AppData\Local\hermes\desktop-plugins\email-plus\plugin.js`）。改文件后桌面端几秒内热加载，也可在命令面板执行 **Reload desktop plugins**。
- 后台接口由网关进程的仪表盘服务（默认 9119 端口）在首次请求时自动热挂载，不需要重启服务；插件必须在 `plugins.enabled` 里启用。
- 如果桌面端把统一插件包的 `desktop/` 半自动拷进后台宿主的 `desktop-plugins/`（本机桌面模式会这样），远端桌面机仍需上面那份手动副本。

## 兼容性自检与自动回退

每次网关启动、插件重载或 CLI 进程发现插件时，插件在真正接管 `email` 平台之前先跑一遍自检：核对内置邮件适配器的关键函数还在，并用假收件配置实际走一遍「定时标题、主题标记、普通回复、附件沿用标题」四条发送路径（屏蔽 SMTP，不联网），同时验证渲染结果不泄露原始 HTML。自检不通过时：

1. 不注册本插件，继续使用内置邮件适配器，邮件照常发送（只是标题回到默认样式）；
2. 用独立的极简 SMTP 发信给 `EMAIL_HOME_ADDRESS`（或 `EMAIL_HOME_CHANNEL`、`EMAIL_ADDRESS`）发告警，同一原因只发一次，恢复后再坏会重新通知；
3. 插件导入阶段就失败的情况由入口函数兜底，同样发告警。

## 安装

目录插件，放在 `$HERMES_HOME/plugins/email-plus/`，在 `plugins.enabled` 中启用：

```sh
HERMES_HOME=/opt/data /opt/hermes/bin/hermes plugins enable email-plus --no-allow-tool-override
```

启用后网关会自动重载插件并重启 `email` 平台适配器。停用即恢复内置行为：

```sh
HERMES_HOME=/opt/data /opt/hermes/bin/hermes plugins disable email-plus
```

## 验证

```sh
cd /opt/data/plugins/email-plus
HERMES_HOME=/opt/data /opt/hermes/.venv/bin/python tests/test_email_plus.py
HERMES_HOME=/opt/data /opt/hermes/.venv/bin/python tests/test_email_plus_studio.py
HERMES_HOME=/opt/data /opt/hermes/bin/hermes plugins doctor /opt/data/plugins/email-plus
```

- 单元测试覆盖：任务编号取标题、正文首行回落、非定时邮件不变、任务级标题覆盖、模板占位符、换行清理、中文标题编码、注册字段保留、独立发送路径、主题标记（两路发送）、模板标记与任务模板字段、状态识别与状态图标、HTML 正文渲染与链接化、Markdown 表格代码与消毒、模板变量、坏模板回退、纯文本+HTML 双版本 MIME、附件沿用标题并线程归组、附件 MIME 类型与中文文件名、最近主题缓存仅限定时媒体、图片附件、独立发送带附件、自检、自检失败回退与告警、告警去重、插件设置传递；以及（studio 套）设置项校验与覆盖、热生效、图标/标题/链接文案/页脚自定义、模板列表与备份删除、语法检查与行号、上传与重名冲突、保存与未保存预览、渲染日志、后台接口（设置、模板 CRUD、预览、校验、任务覆盖、测试发信、渲染记录）。

## 已知边界

- 定时任务带附件时，正文与附件仍是分开的邮件（平台调度层把附件拆出来单独发送），只是标题相同并在线程里归到正文邮件下；主动发信带附件才会合并成一封。
- 定时任务关闭 `wrap_response` 且网关未运行、走独立发送回落时，正文没有 `Cronjob Response:` 首行，标题回落到默认值（这种情况仍可用主题标记）。
- 模板依赖 `jinja2` 与 `markdown`（Hermes 虚拟环境已自带）；缺失时退回内置单一样式，标题功能不受影响。
- 依赖内置模块 `plugins.platforms.email.adapter` 的私有接口；上游改这些函数名时自检会拦住并自动回退，但仍需要人工更新插件代码。
