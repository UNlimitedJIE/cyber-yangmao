# 🐑 cyber-yangmao（赛博薅羊毛）

[![CI](https://github.com/UNlimitedJIE/cyber-yangmao/actions/workflows/ci.yml/badge.svg)](https://github.com/UNlimitedJIE/cyber-yangmao/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

> **不重复造轮子的个人日常自动化编排框架**：手机端 100% 离线 **`MaaFramework`** + 后台复用成熟开源静默签到 + **`GKD`** 弹窗搭档 + **`Apprise`** 每日战报推送。

`cyber-yangmao` 面向**日常主力安卓机 + 电脑（Mac/Windows/Linux）**场景，把生活里高频、真刚需的日常任务（淘金币、支付宝惊喜集市、网上国网电费、高德打车、WPS 会员、什么值得买、顺丰、外卖与茶饮小程序）干净地收拢到一套统一配置与安全护栏之下。

---

## ✨ 为什么做它？（零重复造轮子原则）

| 能力模块 | 直接复用的成熟开源项目 | `cyber-yangmao` 额外提供的价值 |
| :--- | :--- | :--- |
| **手机端执行 & 离线 OCR** | [`MaaXYZ/MaaFramework`](https://github.com/MaaXYZ/MaaFramework) + 官方 PP-OCRv5 中文模型 | 面向**生活 App 的声明式 OCR 流程包**（非固定坐标）+ **主力机防误触安全护栏** |
| **开屏广告与弹窗清理** | [`gkd-kit/gkd`](https://github.com/gkd-kit/gkd)（强烈推荐手机端搭档） | `cym doctor` 联动检查与配合指引 |
| **后台静默接口签到** | [`Sitoi/dailycheckin`](https://github.com/Sitoi/dailycheckin)、[`hex-ci/smzdm_script`](https://github.com/hex-ci/smzdm_script)、社区青龙脚本库 | `upstream/manifest.yaml` 声明式同步、隔离子进程运行、输出自动脱敏 |
| **多渠道日报推送** | [`caronc/apprise`](https://github.com/caronc/apprise)（支持 100+ 渠道）+ macOS 原生通知 | 统一汇总战报 + **金融类 App（云闪付/银行）人工安全提醒清单** |
| **云端免费定时** | GitHub Actions（私有仓库） | 现成 `silent-checkin.yml` 模板，电脑关机也照常跑静默签到 |

---

## 🛡️ 主力机安全设计（Safety First）

1. **100% 离线 OCR，截图零外传**：手机截图仅在本地内存完成 PP-OCRv5 识别，不上传任何云端模型 API，避免主力机弹出短信验证码、微信消息或支付宝余额时发生隐私泄露。
2. **高危界面熔断（Fail-Closed）**：自定义 MaaFramework 识别器实时检测「立即支付、确认付款、免密支付、提交订单、开通花呗、立即借款、确认授权、实名认证」等高危词，**一经命中立即中止当前子任务并弹窗提醒**。
3. **人机验证绝不硬绕（Human-in-the-Loop）**：遇到滑块/图形验证立刻暂停并发送桌面通知，由你手动在手机上划过后自动继续。
4. **金融 App 安全边界**：**云闪付与银行 App** 不做高危自动化，统一放进每日战报末尾的「人工顺手清单」提醒。
5. **防开源泄密体检**：`.gitignore` 默认屏蔽 `.env`、`config.local.yaml`、`*.png`、`upstream/repos/`，并内置 `cym doctor --privacy` 在推送 GitHub 前自动扫描敏感文件与明文凭证。

---

## 📦 覆盖范围一览

### 📱 离线手机端流程（`assets/resource/base/pipeline/`）
* `taobao_coin` — 淘宝：淘金币签到、今日累计宝箱（+30/+50/+100）、支付宝小程序逛逛（遇系统弹窗提醒人工点击）与纯浏览任务
* `taobao_redpacket` — 淘宝：红包签到领现金/元宝与纯浏览任务
* `alipay_market` — 支付宝：惊喜市集、会员积分与纯浏览任务循环
* `sgcc_power` — 网上国网：每日签到与电费积分浏览任务
* `amap_checkin` — 高德地图：我的 / 打车每日签到与积分领取

### ☁️ 后台静默任务（`upstream/manifest.yaml` 可插拔编排）
* 默认内置映射：**WPS 打卡**（`dailycheckin`）、**什么值得买**（`hex-ci/smzdm_script`）
* 预留即插即用槽位：**顺丰速运、美团、饿了么、茶饮小程序（霸王茶姬/瑞幸等）、京东、运营商话费流量、滴滴**（在 `upstream/manifest.local.yaml` 填入你信任的开源仓库即可一键同步运行）

---

## 🚀 快速上手（macOS / Linux / Windows）

### 1. 安装依赖、ADB 与实时投屏（scrcpy）
```bash
# macOS 安装 ADB 与实时投屏工具 scrcpy
brew install android-platform-tools scrcpy

# 克隆并安装本项目（建议 Python 3.10 ~ 3.12）
git clone https://github.com/UNlimitedJIE/cyber-yangmao.git
cd cyber-yangmao
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
# 如果需要使用 dailycheckin（如 WPS 签到），可选安装：
# pip install -e ".[dailycheckin]"
```

### 2. 初始化配置与下载离线中文 OCR 模型
```bash
cym init            # 生成本地 .env 与 config.local.yaml（均已被 gitignore 保护）
cym setup-ocr       # 从 MaaCommonAssets 一键下载官方 PP-OCRv5 简体中文离线模型
cym doctor          # 一键环境与隐私体检
```

### 3. 连接安卓手机（USB 或无线 ADB）
在安卓手机「开发者选项」中开启 **USB 调试** 或 **无线调试**（同一 Wi-Fi 下无需数据线）：
```bash
# 无线调试示例（首次配对后直接 connect 即可）
adb pair <手机IP>:<配对端口>
adb connect <手机IP>:<调试端口>
adb devices
```

> **一加 / OPPO / 真我（ColorOS）机型提示**：
> 1. 在「开发者选项」里除了打开 **USB 调试**，还需要开启底部的 **「禁止权限监控」**，否则系统会拦截 ADB 模拟点击。
> 2. 首次遇到系统弹窗 **「“淘宝”想要打开“支付宝”小程序」** 时，建议勾选 **「始终允许打开」**（或保持默认，脚本内置了自动点「取消」防卡死兜底）。
>
> **强烈建议搭档**：在手机上安装开源的 [**GKD**](https://github.com/gkd-kit/gkd) 并订阅主流去广告/关弹窗规则，可替脚本挡掉 80% 的突发开屏广告与活动浮窗。

> **主力机防频控建议**：
> * 淘宝/支付宝对短时间高频刷任务非常敏感；默认每轮限制为温和档（淘宝 `8` 个、支付宝 `5` 个），遇到「系统出了点问题」最多重试刷新 **1 次** 即安全中止。
> * 想拿满淘金币 10 次/20 次「今日累计奖励」，建议**早晚各跑 1 轮**（错开时间段），不要短时间内连续反复重启硬刷。

### 4. 运行、实时投屏与调试
```bash
cym list                                 # 查看全部任务列表
cym mirror                               # 打开 scrcpy 电脑实时投屏窗口（可随时手动接管）
cym inspect                              # 实时内存截屏 + 离线 OCR 透视（适配新页面/改版神器！）
cym sync-upstream                        # 拉取/更新上游开源静默签到仓库
cym run android taobao_coin --mirror                  # 边投屏边跑淘宝淘金币（默认温和档 8 个）
cym run android taobao_coin --mirror --max-tasks 12   # 按需调整单轮任务上限
cym run android taobao_redpacket --mirror             # 边投屏边跑淘宝红包签到
cym run android alipay_market --mirror                # 边投屏边跑支付宝惊喜市集（行级防下单过滤）
cym run silent                                        # 运行后台静默签到并推送战报
cym run all --mirror                                  # 一键运行后台静默 + 安卓真机全部任务
```

---

## 🔧 App 改版了怎么办？

所有手机端流程均采用 **OCR 文字匹配（而非死板坐标）** 写在 `assets/resource/base/pipeline/*.json` 中：
1. 在手机上打开改版后的活动页面（例如新的支付宝惊喜集市）。
2. 在电脑终端运行 `cym inspect`，立即看到屏幕上所有文字按钮的 OCR 识别结果。
3. 把新的按钮文案补进对应 JSON 的 `"expected": [...]` 数组即可（通常只需改 1~2 行）！欢迎提 PR 一起维护。

---

## ⚠️ 免责与合规声明

* 本项目采用 MIT 协议开源，仅用于**个人日常效率提升、自动化测试与技术研究**。
* 请合理控制执行频率，切勿用于批量养号、恶意刷量或任何违反平台《用户服务协议》的行为。
* 本项目**不提供任何验证码绕过、协议破解或风控对抗功能**；遇到验证均由用户自行手动完成。
* 请妥善保管本地 `.env` 与个人凭证，**切勿将包含 Cookie/Token 的配置文件或手机截图推送至公开仓库**。
