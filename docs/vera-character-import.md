# VERA 正式角色导入

沈见微（VERA）以 `shen_jianwei` 注册到隔离工作树，版本 1。角色使用 `context_profile: layered`、`state_mode: context` 和 `finite_view: true`。核心同时保留艺术成长、普通工薪家庭、经济自立与职业选择、队长职责、克制的心理和表达方式。开局处于首场 Live 筹备与新队友关系。LLM 根据当前对话和来源理解情绪与关系。

## 私有交付物

将本机专用目录设为 `VERA_HOME`。目录和配置分别使用权限 0700、0600。

| 文件 | 用途 |
| --- | --- |
| `VERA-runtime-approved.xlsx` | 经审查的无作者剧透运行版工作簿 |
| `roles/shen_jianwei.json` | 已加载的正式角色配置 |
| `plot/shen_jianwei.json` | 私有剧情分区、线索及确认条件 |
| `visibility-audit.json` | 逐字段、逐样例、逐验收项和作者剧情的分类及原文定位 |
| `knowledge-map.json` | 角色已知、作者已知及运行路径对照 |
| `conflicts-and-decisions.json` | 冲突处理、待作者核实项和原始文件校验 |
| `phase5-review.json` 及实验原始记录 | 合成测试逐轮实际回复、用量及验证资料 |

只读审查原始文件的 18 张表。运行版保留获准的 310 个字段和 27 组原样例，一个公开符号字段去掉了作者专用的命名。另有八条基于作者原文及实测失败改写的表达样例，存在编译角色中，来源记录到相关单元格。人设字段、运行样例、合成测试集与作者库各自保存。原始文件前后 SHA-256 一致。所有带人设原文、私有分区及测试实际回复的文件在本机交付。

## 本地演练与微信准备

下列命令在独立分支工作树中执行。普通终端离线演练可用：

```sh
export VERA_HOME="/绝对路径/vera-author-private"
export PERSONA_DIR="$VERA_HOME/roles"
export PLOT_DIR="$VERA_HOME/plot"
export DATA_DIR="$VERA_HOME/run/console"
uv run --locked bigfatfish run --channel console --demo
```

在终端查看 `/status`。用该演练身份完成应用审批、隐私告知和同意后，运行 `/persona shen_jianwei` 和 `/persona info`。终端默认不为新身份自动审批。用于快速验收时，可先将终端自己的演练申请编号加入此环境的 `ADMIN_IDS`。

真人微信试运行须等待作者确认。届时使用独立数据目录、单独批准的测试微信账号、该环境自己的管理员编号和 DeepSeek 配置，再执行：

```sh
export DATA_DIR="$VERA_HOME/run/wechat"
uv run --locked bigfatfish ilink-login vera-test
uv run --locked bigfatfish run --channel ilink
```

测试账号必须独立于当前服务正在消费的会话。第一个链接命令须由人扫码。确认授权后安排两个角色测试账号，分别验证审批、隐私、角色选择、剧情证据、隔离和恢复。当前交付的运行验证使用终端合成身份和隔离库。正式微信进程与生产 SQLite 保持现有运行版本。
