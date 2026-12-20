# hermes-email-subject

插件 ID：`email-cron-subject`（保持原 ID 兼容已装环境）。

给 Hermes 的定时任务邮件设置真正的邮件标题，并支持 Agent 主动发信时自定义主题。除邮件标题外，外发正文统一改写成 HTML 版，网址和 `hermes://` 深链直接可点；收信、回复、授权、附件和 TLS 全部沿用内置 Email 平台适配器。

## 作用

- 定时任务投递到邮箱时，标题取任务名，默认格式 `[Hermes] <任务名>`。
- 外发邮件同时携带纯文本版和 HTML 版（`multipart/alternative`，带附件时套在 `multipart/mixed` 里）；HTML 版里的网址和 `hermes://` 链接会转成可点击链接，纯文本客户端仍读到原文。
- 这类定时邮件作为新会话发出：不带 `Re:` 前缀，也不带 `In-Reply-To`/`References` 线程头。
- 定时任务带的图片/文件附件仍按原平台拆成单独邮件发送，但沿用正文邮件的自定义标题，并挂在正文邮件的线程下面；定时任务里没有正文、只发附件时也能取到任务标题。附件的 MIME 类型按扩展名推断（不再一律 `application/octet-stream`），中文文件名用 RFC 2231 编码。
- 最近主题缓存只在带定时投递标记（`metadata` 里有 `notify` 或 `job_id`）时启用，避免同一收件地址三分钟内的其他邮件误用定时标题。
- 任意外发邮件（含 `hermes send --to email:...`、邮件回复）可在正文第一行写 `[[subject: 标题]]`，该行会变成真正的邮件主题并从正文删除；标题作为新会话发出。
- `hermes send` 等主动发信带 `MEDIA:` 附件时，正文和附件合并成一封邮件发出，共用自定义标题。
- 普通回复邮件保持原样（`Re: <原主题>` 加线程头）。插件启用时会向会话提示里加一行标记用法说明，Agent 能直接知道这个写法。

## 标题来源与优先级

1. 正文首行的 `[[subject: 标题]]` 标记（大小写、空格容错），优先级最高；
2. 定时任务记录里的 `email_subject` 字段（在 `$HERMES_HOME/cron/jobs.json` 该任务对象里手动加，支持占位符）；
3. 全局模板，默认 `[Hermes] {name}`；
4. 以上都没有时回落到内置行为。

模板占位符：`{name}` 任务名、`{id}` 任务编号、`{date}` 当天日期（Hermes 时区的 `YYYY-MM-DD`）。
全局模板改法：`config.yaml` 的 `plugins.entries.email-cron-subject.settings.subject_template`。

## 兼容性自检与自动回退

每次网关启动、插件重载或 CLI 进程发现插件时，插件在真正接管 `email` 平台之前先跑一遍自检：核对内置邮件适配器的关键函数还在，并用假收件配置实际走一遍「定时标题、主题标记、普通回复、附件沿用标题」四条发送路径（屏蔽 SMTP，不联网）。自检不通过时：

1. 不注册本插件，继续使用内置邮件适配器，邮件照常发送（只是标题回到默认样式）；
2. 用独立的极简 SMTP 发信给 `EMAIL_HOME_ADDRESS`（或 `EMAIL_HOME_CHANNEL`、`EMAIL_ADDRESS`）发告警，同一原因只发一次，恢复后再坏会重新通知；
3. 插件导入阶段就失败的情况由入口函数兜底，同样发告警。

## 安装

目录插件，放在 `$HERMES_HOME/plugins/email-cron-subject/`（`$HERMES_HOME` 默认 `~/.hermes`），在 `plugins.enabled` 中启用。下面 `<Hermes 安装目录>` 指你的 Hermes 源码/安装根目录（官方 Docker 镜像里一般是 `/opt/hermes`）：

```sh
HERMES_HOME=<Hermes 数据目录> <Hermes 安装目录>/bin/hermes plugins enable email-cron-subject --no-allow-tool-override
```

启用后网关会自动重载插件并重启 `email` 平台适配器。停用即恢复内置行为：

```sh
HERMES_HOME=<Hermes 数据目录> <Hermes 安装目录>/bin/hermes plugins disable email-cron-subject
```

## 验证

```sh
cd <Hermes 安装目录>
HERMES_HOME=<Hermes 数据目录> <Python 解释器> <插件目录>/tests/test_email_cron_subject.py
HERMES_HOME=<Hermes 数据目录> <Hermes 安装目录>/bin/hermes plugins doctor <插件目录>
```

单元测试覆盖：任务编号取标题、正文首行回落、非定时邮件不变、任务级标题覆盖、模板占位符、换行清理、中文标题编码、注册字段保留、独立发送路径、主题标记（两路发送）、HTML 正文渲染与链接化、纯文本+HTML 双版本 MIME、附件沿用标题并线程归组、附件 MIME 类型与中文文件名、最近主题缓存仅限定时媒体、图片附件、独立发送带附件、自检、自检失败回退与告警、告警去重。

## 已知边界

- 定时任务带附件时，正文与附件仍是分开的邮件（平台调度层把附件拆出来单独发送），只是标题相同并在线程里归到正文邮件下；主动发信带附件才会合并成一封。
- 定时任务关闭 `wrap_response` 且网关未运行、走独立发送回落时，正文没有 `Cronjob Response:` 首行，标题回落到默认值（这种情况仍可用主题标记）。
- 依赖内置模块 `plugins.platforms.email.adapter` 的私有接口；上游改这些函数名时自检会拦住并自动回退，但仍需要人工更新插件代码。
