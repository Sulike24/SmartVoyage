# 推送到 GitHub 操作说明

本地仓库已就绪：**10 个提交、remote 已关联、工作区干净**。

- 仓库：`https://github.com/Sulike24/SmartVoyage.git`（当前为空）
- 分支：`master`
- 提交数：`10`

## 为什么还没推成功

当前运行环境的网络对 `github.com:443` 做了限制：

| 目标 | 走代理 | 直连 |
|---|---|---|
| `api.github.com` | ✅ HTTP 200 | — |
| `github.com`（git 推送必需） | ❌ 502 | ❌ TLS 握手失败 |

git 推送必须连 `github.com`，所以需要在**能访问 github.com 的网络环境**下操作（如手机热点、其他代理、或公司/学校外网）。

## 推送步骤

### 前置：准备 GitHub Personal Access Token（PAT）

1. GitHub → 头像 → Settings → Developer settings → Personal access tokens → Tokens (classic)
2. Generate new token → 勾选 **`repo`** 权限 → 生成并复制
3. 保管好 token，不要提交到仓库

### 方式 A：命令行推送（推荐，保留全部提交历史）

换到能访问 github.com 的网络后，在项目目录执行：

```bash
cd D:\xm_py\04-代码\00-full-code\SmartVoyage

# 用环境变量临时携带 token（不写入仓库、不留在历史里）
set GH_TOKEN=你的token
git push -u origin master
```

Windows 会弹出凭据框时，用户名填 `Sulike24`，密码填 **PAT**（不是 GitHub 登录密码）。

如果希望完全非交互（把 token 直接拼进 URL，注意别进 shell 历史）：

```bash
git push https://Sulike24:你的token@github.com/Sulike24/SmartVoyage.git master
```

### 方式 B：让 WorkBuddy 代推

换好网络后，把 PAT 发给 WorkBuddy，并说明"网络已就绪，可以推送"。我会用环境变量读 token 执行推送，token 不落盘、不回显。

## 推送后验证

```bash
git ls-remote origin        # 应看到 10 个提交对应的 ref
```

或打开 https://github.com/Sulike24/SmartVoyage 看到代码和提交历史。

## 安全提醒

- `.env`（含 API 密钥）已被 `.gitignore` 忽略，**不会**被推送。已实测确认。
- `.venv/`、`.idea/`、`logs/`、`*.pyc` 同样被忽略。
- 若不小心把 token 提交进仓库，立即去 GitHub 吊销该 token。
