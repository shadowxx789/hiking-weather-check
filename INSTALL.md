# 安装说明（给 AI Agent）

用户让你安装或更新 hiking-weather-check 时，按下面的步骤做。

## 安装

1. **放到哪里**：放在你自己的全局 Skill 目录下，目录名用 `hiking-weather-check`。不确定目录时，查 `README.md` 里的「Supported agents and install paths」表（中文版 `README.zh-CN.md` 的「支持的 Agent 与安装路径」）。直接 `git clone`，不要用软链接指向别处的工作副本。
   ```bash
   git clone https://github.com/shadowxx789/hiking-weather-check.git <SKILL_DIR>/hiking-weather-check
   ```
   目录已存在且就是本仓库时，改为执行下面「更新」一节。
2. **自检**：计算部分只需要 Python 3.9+ 标准库，不用 `pip install`，不用 API key。两条命令都要能正常输出帮助：
   ```bash
   python3 <SKILL_DIR>/hiking-weather-check/scripts/analyze_route.py --help
   python3 <SKILL_DIR>/hiking-weather-check/scripts/render_report.py --help
   ```
3. **检查 PDF 依赖**：PDF 简报用本机的 Chrome、Chromium 或 Edge 渲染。macOS 看 `/Applications` 下有没有，Linux 用 `which google-chrome chromium chromium-browser`。也可以让用户设置环境变量 `CHROME_PATH`。没有也能用，简报会改成 Markdown。
4. **检查个人档案**：看 `~/.config/hiking-weather-check/profile.md` 是否存在。不存在时不要擅自创建，告诉用户有两种选择：现在运行 `python3 <SKILL_DIR>/hiking-weather-check/scripts/analyze_route.py calibrate --init` 建档，或者先直接评估一条路线，结束后再建。
5. **读 `SKILL.md`**，了解触发条件和执行流程。
6. **向用户汇报**：
   - 安装路径
   - 两条自检命令是否通过
   - 是否找到 Chrome / Chromium（决定能不能出 PDF）
   - 个人档案是否存在
   - 接下来只要发 GPX 轨迹（或山峰名称 + 海拔）和出行日期就能开始

## 更新

```bash
git -C <SKILL_DIR>/hiking-weather-check pull --ff-only
```

- 拉取失败，通常是本地文件被改过。把 `git status` 和 `git diff` 的结果给用户看，不要强行覆盖或重置。
- 更新后要开一个新会话才会读到新版 `SKILL.md`。
- 不要修改 Skill 目录里的文件。有改进想法就告诉用户。你自己环境特有的规则（比如聊天平台的文件发送方式）记在你自己的记忆或配置里，不要写进本仓库的文件。
