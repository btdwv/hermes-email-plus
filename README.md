# email-cron-subject

给 Hermes 的定时任务邮件设置真正的邮件标题，并支持 Agent 主动发信时自定义主题。只改外发主题这一层，收信、回复、授权、附件和 TLS 全部沿用内置 Email 平台适配器。

## 作用

- 定时任务投递到邮箱时，标题取任务名，默认格式 `[Hermes] <任务名>`。
- 这类定时邮件作为新会话发出：不带 `Re:` 前缀，也不带 `In-Reply-To`/`References` 线程头。
- 任意外发邮件（含 `hermes send --to email:...`、邮件回复）可在正文第一行写 `[[subject: 标题]]`，该行会变成真正的邮件主题并从正文删除；标题作为新会话发出。
- 普通回复邮件保持原样（`Re: <原主题>` 加线程头）。插件启用时会向会话提示里加一行标记用法说明，Agent 能直接知道这个写法。

## 标题来源与优先级

1. 正文首行的 `[[subject: 标题]]` 标记（大小写、空格容错），优先级最高；
2. 定时任务记录里的 `email_subject` 字段（在 `$HERMES_HOME/cron/jobs.json` 该任务对象里手动加，支持占位符）；
3. 全局模板，默认 `[Hermes] {name}`；
4. 以上都没有时回落到内置行为。

模板占位符：`{name}` 任务名、`{id}` 任务编号、`{date}` 当天日期（Hermes 时区的 `YYYY-MM-DD`）。
全局模板改法：`config.yaml` 的 `plugins.entries.email-cron-subject.settings.subject_template`。

## 兼容性自检与自动回退

每次网关启动、插件重载或 CLI 进程发现插件时，插件在真正接管 `email` 平台之前先跑一遍自检：核对内置邮件适配器的关键函数还在，并用假收件配置实际走一遍「定时标题、主题标记、普通回复」三条发送路径（屏蔽 SMTP，不联网）。自检不通过时：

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

单元测试覆盖：任务编号取标题、正文首行回落、非定时邮件不变、任务级标题覆盖、模板占位符、换行清理、中文标题编码、注册字段保留、独立发送路径、主题标记（两路发送）、自检、自检失败回退与告警、告警去重。

## 已知边界

- 定时任务附带的图片/文件附件仍走原平台的多媒体发送方法，拿不到任务编号，附件邮件沿用原主题；正文邮件标题正常。
- 定时任务关闭 `wrap_response` 且网关未运行、走独立发送回落时，正文没有 `Cronjob Response:` 首行，标题回落到默认值（这种情况仍可用主题标记）。
- 依赖内置模块 `plugins.platforms.email.adapter` 的私有接口；上游改这些函数名时自检会拦住并自动回退，但仍需要人工更新插件代码。
