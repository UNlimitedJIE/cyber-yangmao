# 上游静默签到编排目录 (`upstream/`)

`cyber-yangmao` 坚持**不重复造轮子**：不把第三方平台的 HTTP 逆向脚本硬编码进本仓库，而是通过 `manifest.yaml` 声明式拉取和编排活跃的开源签到项目。

## 使用方法

1. 查看 `upstream/manifest.yaml` 中已内置的上游映射（如 `hex-ci/smzdm_script`、`Sitoi/dailycheckin`）。
2. 如需绑定更多你信任的社区青龙脚本（顺丰、美团、饿了么、霸王茶姬、京东、运营商、滴滴等），新建 `upstream/manifest.local.yaml`（已被 `.gitignore` 忽略，不会被提交）覆盖对应条目：
   ```yaml
   upstreams:
     community_sf:
       name: "顺丰速运"
       kind: "git_python"
       repo_url: "https://github.com/<owner>/<repo>.git"
       script: "sf.py"
       required_env: ["SF_COOKIE"]
   ```
3. 运行同步与执行：
   ```bash
   cym sync-upstream
   cym run silent
   ```

> **安全提醒**：运行任何第三方上游脚本前，请务必自行审查其源码，只信任完全开源、无隐私外传风险的仓库。
