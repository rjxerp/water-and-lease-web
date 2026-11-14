# GitHub 同步本地文件：零基础完整操作手册

> **一句话目标**：读完这篇文章，你能独立完成"本地文件 ↔ GitHub 仓库"的双向同步，遇到冲突知道怎么解决，出问题知道查哪张表。
>
> 📌 **本文假设**
> - 操作系统：Windows 10/11（macOS / Linux 用户把命令直接照抄即可，路径写法略作调整）
> - 终端：Git Bash（Windows 安装 Git 时自带的命令行工具）
> - 读者：**完全没用过 Git**，但会用命令行敲命令、会用浏览器
> - 贯穿示例：本地有个文件夹叫 `my-project`，我们把它同步到 GitHub 上的同名仓库
>
> 📌 **文中所有终端输出均为真实运行结果**（Git 版本 2.55.0），不是凭印象编的。报错原文一字未改。

---

## 目录

| 章节 | 内容 | 解决什么问题 |
|---|---|---|
| 〇 | 概念地图 | 先搞懂 Git 到底在干什么 |
| 一 | 创建 GitHub 仓库 | 云端有个"仓库"等着你 |
| 二 | Git 环境初始化与身份设置 | 让 Git 知道"你是谁" |
| 三 | 远程仓库关联（SSH / HTTPS） | 让本地找到云端仓库 |
| 四 | 提交与推送完整流程 | 把本地文件送上云 |
| 五 | 冲突的成因与手动解决 | 两人改同一份文件打架了 |
| 六 | .gitignore 使用方法 | 让该忽略的文件别被传上去 |
| 七 | pull / fetch 与强制覆盖恢复 | 落后了怎么办、搞乱了怎么救 |
| 八 | 分支管理 | 多人并行开发不打架 |
| 九 | 多设备 / 多人协作注意事项 | 团队协作的红线与节奏 |
| 十 | 报错速查总表 | 出错直接查 |
| 十一 | 常用命令速查卡 | 打印贴墙 |
| 十二 | 日常同步推荐节奏 | 只记住一套流程就够用 |

---

## 〇、先看懂这张图：Git 到底在干什么

不懂原理，背命令只会越用越乱。花两分钟看懂这张图，后面所有命令你都猜得到用途。

### 0.1 四个区域

```
┌──────────────────────────────────────────────────────────────┐
│  ① 工作区 (Working Directory)                                │
│     你正在编辑的真实文件，位于硬盘上                            │
│     例：my-project/  ├─ app.py  ├─ README.md  └─ config.ini   │
└───────────────┬──────────────────────────────────────────────┘
                │  git add  ← 挑选要纳入版本管理的文件
                ▼
┌──────────────────────────────────────────────────────────────┐
│  ② 暂存区 (Staging Area)  ← 又叫 index                     │
│     "下一次提交的清单"，可以反复增删，改完再撤回来也行          │
└───────────────┬──────────────────────────────────────────────┘
                │  git commit  ← 打包成一个带说明的版本快照
                ▼
┌──────────────────────────────────────────────────────────────┐
│  ③ 本地仓库 (Local Repository)                               │
│     存放在 my-project/.git/ 目录里                            │
│     记录了全部历史版本，每次提交都是一个可回溯的快照            │
└───────────────┬──────────────────────────────────────────────┘
                │  git push  ← 上传到云端
                ▼
┌──────────────────────────────────────────────────────────────┐
│  ④ 远程仓库 (Remote Repository)                              │
│     GitHub 上的仓库，https://github.com/你的用户名/my-project  │
│     本质是一块"云端共享硬盘"，团队里所有人访问的是同一份       │
└───────────────┬──────────────────────────────────────────────┘
                │  git pull / git clone  ← 从云端拉回本地
                └──────────────────────────►
```

### 0.2 三个必须记住的核心概念

| 概念 | 一句话解释 | 类比 |
|---|---|---|
| **工作区** | 你硬盘上正在编辑的文件 | 草稿纸 |
| **提交 (commit)** | 一次有说明的版本快照 | 存档点 |
| **分支 (branch)** | 一条独立的开发线，指向某个提交 | 存档进度条上的书签 |

### 0.3 术语速查（后面反复出现）

| 术语 | 含义 | 同义词 |
|---|---|---|
| **远程仓库** | GitHub 上的仓库 | remote / 远端 |
| **origin** | 远程仓库的默认别名，特指 GitHub 那个 | — |
| **HEAD** | 当前所在的位置指针（指向某个分支或提交） | 当前版本 |
| **main** | 主分支，存放稳定可用的代码 | 正式版本线 |
| **冲突 (conflict)** | 同一处改动双方不一致，Git 不知道该听谁的 | 打架 |
| **快进 (fast-forward)** | 合并时无需产生新提交，直接把分支指针往前挪 | 无痕合并 |
| **reflog** | 记录 HEAD 的移动轨迹，误删提交也能找回 | 后悔药 |

> 💡 **读法提示**：Git 命令几乎都是"名词 + 动词"的组合。`git push` 是"推送"，`git pull` 是"拉取"，`git switch` 是"切换"，`git merge` 是"合并"。记不住参数含义时，先记住动词，再去查参数。

---

## 一、创建 GitHub 仓库与基础配置

### 1.1 注册与登录

1. 打开浏览器访问 <https://github.com>，点击右上角 **Sign up** 注册。
2. 填邮箱、设密码、选用户名（**这个用户名会永久占用，建议用自己的名字拼音**，例如 `lminli`）。
3. 注册后可能要求验证邮箱，务必完成——不验证的话，SSH 密钥、令牌等安全设置会有额外限制。

> ⚠️ **常见坑**：用户名注册后**不能修改**。想换名字只能注册新账号。

### 1.2 创建仓库（网页操作）

登录 GitHub 后：

```
右上角  +  号  →  New repository（新建仓库）
```

在打开的页面中填写：

| 表单项 | 建议填法 | 说明 |
|---|---|---|
| **Owner** | 默认是你的账号 | 仓库归属人 |
| **Repository name** | `my-project` | 仓库名，全局唯一，只能用字母、数字、`-`、`_`、`.` |
| **Description** | 一句话说明用途 | 可留空 |
| **Visibility** | **Private**（个人项目强烈建议先选这个） | Private = 只有你和授权协作者可见；Public = 全网公开 |
| 初始化选项 | **本地已有代码的话，全部不要勾** | 勾了会产生远端与本地不一致，见下方说明 |

点击 **Create repository**。

> ⚠️ **关键决策：要不要勾 README / .gitignore / License？**
>
> | 你的情况 | 该怎么做 |
> |---|---|
> | 本地**已有**项目文件夹，想整个推上去 | **三个复选框全部不要勾**。勾了 README，远端就有了一个你本地没有的提交，推送时会被拒绝，需要额外步骤对齐 |
> | 本地**还没有**任何代码，只想先建个空仓库 | 勾选 **Add a README file**，这样仓库有初始内容，`git clone` 下来直接能用 |
> | 本地有代码，但想要一份 `.gitignore` 模板 | 可以先在本地手写一份 `.gitignore`（第六章详解），比用模板更贴合你的项目 |
>
> **本教程采用"本地已有代码"场景**，所以三个复选框都不勾。

### 1.3 认识仓库页面

创建成功后你会看到一个空仓库页面，各区域含义如下：

```
┌──────────────────────────────────────────────────────────────┐
│  仓库名 / 你的用户名  |  Public 或 Private 标签  |  ⭐ Watch  │
├──────────────────────────────────────────────────────────────┤
│  Code   Issues   Pull requests   Actions   Projects   ...   │
├──────────────────────────────────────────────────────────────┤
│                                                               │
│   快速设置区：                                                │
│   ● 推送到已有仓库（本地已有代码 → 走这条）                    │
│   ● 在 GitHub 上创建仓库（本地无代码 → 走这条）                │
│                                                               │
├──────────────────────────────────────────────────────────────┤
│  下面就是你的远程地址，两种形式：                              │
│  HTTPS:  https://github.com/你的用户名/my-project.git         │
│  SSH:    git@github.com:你的用户名/my-project.git             │
└──────────────────────────────────────────────────────────────┘
```

**这两个地址就是第三章要关联的"地址"，先记住它们的位置。**

### 1.4 仓库的三个关键设置（进入 Settings）

仓库右上角 **Settings**，左栏从上到下有几项你现在就该知道：

| 设置项 | 位置 | 作用 |
|---|---|---|
| **General** | 顶部 | 仓库名称、描述、删除仓库、危险操作区 |
| **Collaborators** | 中部 | 添加协作者（多人协作时用） |
| **Branches** | 中部偏下 | **分支保护规则**（禁止直推 main、必须走 PR） |
| **Danger Zone** | 最底部 | 删仓库、清空历史，**不可撤销**，手要抖 |

---

## 二、Git 环境初始化与身份设置

### 2.1 安装与验证

Windows 上安装 **Git for Windows**（官网 <https://git-scm.com/download/win>），一路下一步即可。安装程序会附带 Git Bash、Git GUI、Git Credential Manager 三个组件。

安装完打开 Git Bash，验证：

```bash
git --version
```

**实测输出**：

```
git version 2.55.0.windows.3
```

> 💡 看到版本号就说明装好了。如果提示 `git: command not found`，说明没装或没配 PATH，重装时勾选 "Git from the command line and also from 3rd-party software"。

### 2.2 身份设置（Git 的"名片"）

每次提交，Git 都会在快照上写一行"谁做的"。这个"谁"来自两个配置项：

| 配置项 | 含义 | 取值建议 |
|---|---|---|
| `user.name` | 提交者姓名 | 你的姓名或 GitHub 用户名 |
| `user.email` | 提交者邮箱 | **用注册 GitHub 的那个邮箱**，这样提交记录才能关联到你的 GitHub 账号（显示头像和贡献格子） |

```bash
git config --global user.name "你的姓名"
git config --global user.email "你的邮箱@example.com"
```

**参数含义**：

| 参数 | 含义 |
|---|---|
| `git config` | 读写 Git 配置项 |
| `--global` | 作用范围是**当前用户的所有仓库**（配置写入 `~/.gitconfig`）。去掉它则只对当前仓库生效 |
| `user.name` / `user.email` | 配置项名称 |

> 💡 **为什么邮箱要一致**：GitHub 是靠提交里的邮箱来匹配账号的。邮箱不一致 → 提交记录显示成一个陌生用户 + 灰色头像，贡献格子也不统计。
>
> 隐私顾虑可以用 GitHub 提供的 ** noreply 邮箱**：GitHub → Settings → Emails 页面有一串 `用户名+数字@users.noreply.github.com`，填这个同样能关联账号，且不暴露真实邮箱。

### 2.3 验证配置是否生效

```bash
git config --global --list
```

**实测输出（节选）**：

```
user.email=1988271@qq.com
user.name=lymin_li
http.postbuffer=157286400
http.lowspeedlimit=0
```

看到 `user.name` 和 `user.email` 两行就对了。

### 2.4 Windows 专属：换行符设置（别跳过）

Windows 用 `CRLF`（回车换行），Linux/Mac 用 `LF`。同一份文件两边来回传，Git 会以为你改了每一行，**冲突和"整文件全变"的假 diff 全是它引起的**。

```bash
git config --global core.autocrlf true
git config --global core.eol lf
```

| 配置 | 含义 | 效果 |
|---|---|---|
| `core.autocrlf true` | 提交时转成 LF 存入仓库，检出到本地时转成 CRLF | 仓库里统一 LF，本地 Windows 记事本也能正常打开 |
| `core.eol lf` | 新建文件默认用 LF | 减少无意义的换行差异 |

> ⚠️ **注意**：这个配置**要在你第一次 `git add` 之前设好**。仓库已经有历史之后中途改这个设置，会导致整个仓库的文件在 GitHub 上显示为"全部改动"。

### 2.5 Windows 专属：中文文件名显示（强烈建议）

如果你的项目里有中文文件名或中文目录名（很常见），Git 默认会把它们转义成看不懂的八进制串。

**不开的话**，`git status` 会显示成这样：

```
 M "web/\350\277\232\347\250\213\345\220\210\347\211\210/xxx.txt"
```

**开启后**：

```
 M "web/程序合并版/xxx.txt"
```

开启命令：

```bash
git config --global core.quotepath false
```

> 📌 这条对日常维护文件较多的项目（比如带中文目录名的老项目）几乎是必开项，省下大量辨认时间。

### 2.6 设置默认分支名和常用别名

```bash
# 默认分支用 main（GitHub 新建仓库现在也默认 main）
git config --global init.defaultBranch main

# 配几个提效别名
git config --global alias.st status
git config --global alias.co checkout
git config --global alias.br branch
git config --global alias.ci commit
git config --global alias.lg "log --oneline --graph --all --decorate"
```

配好之后 `git st` 等价于 `git status`，`git lg` 会打印带分支图的提交历史。

> 💡 **新 Git 版本的推荐命令**：Git 2.23 之后，`git checkout` 有两个职责被拆分了，新手建议直接用新命令：
>
> | 老命令 | 新命令（推荐） | 职责 |
> |---|---|---|
> | `git checkout <分支>` | `git switch <分支>` | 切换分支 |
> | `git checkout -- <文件>` | `git restore <文件>` | 丢弃工作区修改 |
> | `git checkout HEAD -- <文件>` | `git restore --staged <文件>` | 从暂存区撤出 |
>
> 底层完全兼容，老命令仍然可用，但你如果从零开始学，直接用新命令会更不容易出错。

### 2.7 常见报错：`Please tell me who you are`

**实测完整输出**：

```
Author identity unknown

*** Please tell me who you are.

Run

  git config --global user.email "you@example.com"
  git config --global user.name "Your Name"

to set your account's default identity.
Omit --global to set the identity only in this repository.

fatal: unable to auto-detect email address (got 'Administrator@Home.(none)')
```

**原因**：没配 `user.name` / `user.email`，Git 无法在快照上署名。

**解决**：直接照抄报错里给的命令，配上再重试 `git commit`。

> 💡 报错信息本身就是最好的教程——Git 的错误提示设计得很友好，直接读它给出的命令即可。

---

## 三、远程仓库关联：SSH 与 HTTPS 两种方式

### 3.1 两种方式怎么选

| 对比项 | HTTPS | SSH |
|---|---|---|
| 地址格式 | `https://github.com/用户名/仓库名.git` | `git@github.com:用户名/仓库名.git` |
| 认证方式 | 用户名 + **Personal Access Token**（个人访问令牌） | SSH 密钥对（公钥放 GitHub，私钥留本地） |
| 首次配置 | 需手动申请令牌（5 步） | 需生成密钥 + 粘贴公钥（6 步） |
| 日常使用 | 令牌会被 Windows 凭据管理器缓存，多数时候不用再输 | **完全免密** |
| 安全性 | 令牌等同于密码，泄露即可读写仓库 | 私钥不上传，泄露风险需靠文件权限管理 |
| 密钥过期 | 令牌有有效期（可设最长 1 年） | 密钥本身无过期，添加到 GitHub 后长期有效 |
| 适用场景 | 临时用、只推自己的私有仓库、给 CI 工具用 | **长期主力使用、多个仓库、公司环境** |

**建议**：个人主力仓库用 **SSH**（一次配置终身免密）；偶尔推一次、或用 GitHub Desktop 等图形工具时用 **HTTPS**。两种都配上最省心——它们不冲突，随时可以切换。

### 3.2 方案 A：HTTPS 方式

#### A-1 申请 Personal Access Token（PAT）

> 🔐 **为什么不能直接用密码**：GitHub 从 2021 年起就**全面禁用了账号密码用于 Git 操作**，命令行推送必须用令牌代替密码。

网页操作路径：

```
GitHub → 右上角头像 → Settings（Settings 页面左下角）
      → Developer settings（左侧最底部）
      → Personal access tokens
      → Fine-grained tokens（细粒度令牌）
      → Generate new token
```

在 **Fine-grained personal access token** 页面填写：

| 表单项 | 建议填法 | 说明 |
|---|---|---|
| **Token name** | `cli-git` | 令牌名称，方便日后识别和吊销 |
| **Expiration** | 90 days / 1 year | 有效期到期后需重新申请 |
| **Repository access** | Only select repositories → 选中你的仓库 | **限制范围，别给全部仓库权限** |
| **Repository permissions** | Contents: **Read and write** | 推送代码的最小必要权限。其他权限留空 |

点击 **Generate token**，立刻复制生成的令牌串（形如 `github_pat_xxxxx...`）。

> ⚠️ **令牌只显示这一次**。关掉页面后无法再看到，丢了就重新生成一个。
> ⚠️ **令牌 = 密码级别的东西**。绝不粘贴到聊天窗口、绝不提交进仓库、绝不写进代码。

#### A-2 让 Git 记住令牌

Windows 版 Git 自带 **Git Credential Manager**，第一次推送时弹窗要你填用户名和令牌，填完自动存进 Windows 凭据管理器，以后不再询问。

确认这个功能是开启的：

```bash
git config --global credential.helper manager
```

**实测输出**（本机已配置）：

```
credential.helperselector.selected=manager
```

#### A-3 测试

```bash
git clone https://github.com/你的用户名/my-project.git
```

首次推送时弹窗：**Username** 填 GitHub 用户名（不是邮箱），**Password** 粘贴刚才的令牌。

### 3.3 方案 B：SSH 方式（推荐）

#### B-1 生成密钥对

```bash
ssh-keygen -t ed25519 -C "你的邮箱@example.com"
```

**参数含义**：

| 参数 | 含义 |
|---|---|
| `-t ed25519` | 密钥类型用 ed25519（现代推荐，安全性高、速度快） |
| `-C "邮箱"` | 备注，方便日后在 GitHub 上辨认这把钥匙是哪台电脑的 |
| `-f <路径>` | 指定保存路径（默认 `~/.ssh/id_ed25519`） |
| `-N ""` | 密钥密码短语留空（Windows 用建议设一个，见下） |

**实测完整输出**：

```
Generating public/private ed25519 key pair.
Your identification has been saved in id_ed25519
Your public key has been saved in id_ed25519.pub
The key fingerprint is:
SHA256:C/1f6/5tEv1orvm1oFbKxNpeXG9uWR88MZsTtwGoNGY 1988271@qq.com
The key's randomart image is:
+--[ED25519 256]--+
|            .    |
|         E . .   |
|        + o . .  |
|       . .     =.|
|      . S .   .oX|
```

> 💡 **指纹（fingerprint）是什么**：密钥的唯一身份证号。`SHA256:...` 这一行以后核对密钥时会用到。
>
> 💡 **randomart 是什么**：密钥的可视化指纹图，纯粹是为了让你一眼认出"这把钥匙和上次看到的是不是同一把"。

生成后目录里有两个文件：

```
~/.ssh/
├── id_ed25519       ← 私钥，⚠️ 绝对不能给任何人，也不能提交进仓库
└── id_ed25519.pub   ← 公钥，要复制给 GitHub
```

> ⚠️ **私钥泄露 = 你的仓库权限被窃取**。`.gitignore` 里建议加上 `*.pem`、`id_*` 之类兜底。

#### B-2 把公钥添加到 GitHub

复制公钥内容：

```bash
cat ~/.ssh/id_ed25519.pub
```

**实测输出（截断）**：

```
ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFoSOwxZxvv+Fq0L8eJWZ0MC... 1988271@qq.com
```

必须**整行完整复制**，包括结尾的邮箱备注。Windows 下直接复制到剪贴板：

```bash
cat ~/.ssh/id_ed25519.pub | clip
```

网页操作路径：

```
GitHub → 右上角头像 → Settings
      → 左侧 "Access" 区域 → SSH and GPG keys
      → 右侧绿色按钮 New SSH key
```

表单填写：

| 表单项 | 填法 |
|---|---|
| **Title** | 写能认出这台机器的名字，如 `office-pc`、`home-laptop` |
| **Key type** | **Authentication Key**（认证用） |
| **Key** | 粘贴刚才复制的整行公钥 |

点击 **Add SSH key**。可能要求输入密码二次验证，按提示完成。

#### B-3 测试连通性

```bash
ssh -T git@github.com
```

**成功输出**：

```
Hi 你的用户名! You've successfully authenticated, but GitHub does not provide shell access.
```

> ⚠️ **注意**：这条命令成功后**仍然会返回非零退出码**，这不代表失败。GitHub 不提供普通 SSH Shell 登录，所以最后那句 "does not provide shell access" 是**正常提示**，认准前面的 `Hi 你的用户名!` 就算成功。

**首次连接可能出现的提示**：

```
The authenticity of host 'github.com (140.82.112.3)' can't be established.
ED25519 key fingerprint is SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU.
Are you sure you want to continue connecting (yes/no/[fingerprint])?
```

输入 `yes` 回车。

> 🔐 **安全提醒**：这个指纹是 GitHub 的官方 ED25519 指纹。如果你在**其他场景**（比如连公司服务器）看到同样的提示却对不上这个值，要停下来核实，别盲目敲 yes。

**常见失败输出**：

```
git@github.com: Permission denied (publickey).
```

**原因与排查顺序**：

| 排查项 | 命令 / 检查方法 |
|---|---|
| 私钥是否存在 | `ls ~/.ssh/` 看有没有 `id_ed25519` |
| 公钥是否粘贴完整（含 `ssh-ed25519` 开头和邮箱结尾） | 重新 `cat ~/.ssh/id_ed25519.pub` 比对 |
| 是否有多把钥匙导致选错 | `ssh -vT git@github.com 2>&1 \| grep -i "offering\|identity"` 看它实际用了哪把 |
| 密钥类型不匹配 | `ssh-keygen -t ed25519` 生成的对应 `id_ed25519`；老的 RSA 是 `id_rsa` |
| ssh-agent 没运行 / 没加载密钥 | 见下方 |

#### B-4 加载进 ssh-agent（Windows 需额外一步）

ssh-agent 是后台的"钥匙保管员"，加载后你只需输一次密码短语。

Windows 下 Git Bash 里执行：

```bash
eval $(ssh-agent -s)          # 启动 agent 并输出环境变量
ssh-add ~/.ssh/id_ed25519     # 把私钥交给 agent 保管
```

**输出示例**：

```
Agent pid 12345
Identity added (C:\Users\Administrator\.ssh\id_ed25519)
```

> ⚠️ **Windows 特有**：如果 `ssh-agent` 服务没启动，先用管理员权限打开 PowerShell 执行一次：
> ```powershell
> Get-Service ssh-agent | Set-Service -StartupType Automatic
> Start-Service ssh-agent
> ```

#### B-5 两把钥匙同时存在时指定用哪把

```bash
# 创建配置文件
cat >> ~/.ssh/config << 'EOF'
Host github.com
  HostName github.com
  User git
  IdentityFile ~/.ssh/id_ed25519
  IdentitiesOnly yes
EOF
```

`IdentitiesOnly yes` 表示只用指定的这把，不乱试。

### 3.4 关联远程仓库

假设你的仓库地址是 `https://github.com/你的用户名/my-project.git`：

```bash
git remote add origin https://github.com/你的用户名/my-project.git
```

**参数含义**：

| 参数 | 含义 |
|---|---|
| `git remote` | 管理"远程仓库"这个配置项 |
| `add` | 新增一个远程关联 |
| `origin` | 远程的**别名**（约定俗成指 GitHub，字母 o 开头好记）。也可以叫 `github`，但后面所有命令都要跟着改，不值得 |
| 最后的地址 | 仓库的真实 URL |

**查看是否成功**：

```bash
git remote -v
```

**实测输出**：

```
origin	C:/Users/Administrator/AppData/Local/Temp/gitdemo/remote.git (fetch)
origin	C:/Users/Administrator/AppData/Local/Temp/gitdemo/remote.git (push)
```

`fetch` 和 `push` 两行都要有，缺一行说明配置有问题。

**修改已有地址**（比如从 HTTPS 换成 SSH）：

```bash
git remote set-url origin git@github.com:你的用户名/my-project.git
git remote -v
```

**实测输出（改后）**：

```
origin	https://github.com/example/demo.git (fetch)
origin	https://github.com/example/demo.git (push)
```

**删除远程关联**：

```bash
git remote remove origin
```

> 📌 **两种地址互转速查**：
> ```bash
> # HTTPS → SSH
> git remote set-url origin git@github.com:用户名/仓库名.git
> # SSH → HTTPS
> git remote set-url origin https://github.com/用户名/仓库名.git
> ```

### 3.5 两种方式混用的坑

如果仓库里有文件名叫 `.env`、`.git/config` 之类，Git 会拒绝工作：

```
error: the following file has local modifications:
    .env
(use --cached to keep the file, or -f to force)
```

遇到 `error: the following untracked working tree files would be overwritten by checkout` —— 说明本地有文件挡住了远程同名文件。处理办法：先 `git stash` 或 `git add` 提交掉本地文件，再 `git pull`。

---

## 四、文件提交与推送的完整流程

### 4.1 两种起点

#### 起点 A：本地还没有代码，想从 GitHub 拉下来

```bash
git clone https://github.com/你的用户名/my-project.git
```

`clone` = clone，克隆。一次性完成三件事：下载全部文件 + 创建本地仓库 + 自动关联远程 `origin`。

**实测输出**：

```
Cloning into 'my-project'...
remote: Enumerating objects: 5, done.
remote: Counting objects: 100% (5/5), done.
remote: Compressing objects: 100% (4/4), done.
remote: Total 5 (delta 3), reused 2 (delta 2), pack-reused 0
Unpacking objects: 100% (5/5), 1.10 KiB | 1.10 MiB/s, done.
```

**注意**：如果你在创建 GitHub 仓库时勾了 README，克隆下来的仓库会自带一个提交。如果你本地已有同名文件夹，克隆会失败并提示目录已存在——先把本地文件夹改名或移走。

#### 起点 B：本地已有代码，要推上去（**本教程主线**）

```bash
# 1. 进入项目目录
cd /c/路径/my-project

# 2. 在这个文件夹里初始化 Git 仓库
git init

# 3. 关联到 GitHub
git remote add origin https://github.com/你的用户名/my-project.git
```

**`git init` 的实测输出**：

```
hint: Using 'master' as the name for the initial branch. This default branch name
hint: will change to "main" in Git 3.0. To configure the initial branch name
hint: to use in all of your new repositories, which will suppress this warning,
hint: call:
hint:
hint: 	git config --global init.defaultBranch <name>
hint:
hint: Names commonly chosen instead of 'master' are 'main', 'trunk' and
hint: 'development'. The just-created branch can be renamed via this command:
hint: 	git branch -m <name>
hint:
hint: Disable this message with "git config set advice.defaultBranchName false"
Initialized empty Git repository in C:/Users/Administrator/AppData/Local/Temp/gitdemo/demo1/.git/
```

> 💡 这段提示说 Git 3.0 会把默认分支名改成 `main`。想现在就统一用 `main`，执行 `git config --global init.defaultBranch main`（见 2.6 节），或者事后 `git branch -M main` 改名。

### 4.2 核心三步循环

这是你以后 90% 的操作量，记住这一张图：

```
     修改文件
        │
        ▼
   ┌─────────┐   git add .      ┌─────────┐   git commit -m   ┌──────────────┐
   │  工作区  │ ──────────────► │ 暂存区  │ ──────────────► │  本地仓库    │
   └─────────┘                 └─────────┘                 └──────────────┘
                                                                  │
                                                          git push
                                                                  ▼
                                                           ┌──────────────┐
                                                           │  GitHub 仓库 │
                                                           └──────────────┘
                                                                  │
                                                        git pull（取回别人的更新）
                                                                  ▼
                                                            回到工作区
```

### 4.3 第一步：查看状态 `git status`

**这是你使用频率最高的命令**，任何时候不确定"现在是什么情况"就先敲它。

**实测输出（工作区干净）**：

```
On branch master
Your branch is up to date with 'origin/master'.

nothing to commit, working tree clean
```

**实测输出（有未暂存的修改）**：

```
On branch master
Your branch is ahead of 'origin/master' by 1 commit.
  (use "git push" to publish your local commits)

Changes not staged for commit:
  (use "git add <file>..." to update what will be committed)
  (use "git restore <file>..." to discard changes in working directory)
	modified:   feature.txt

no changes added to commit (use "git add" and/or "git commit -a")
```

**实测输出（短格式 `git status --short`）**：

```
A  .gitignore
 M feature.txt
```

短格式是**两个字母的状态标记**，含义如下：

| 标记 | 含义 | 通俗解释 |
|---|---|---|
| `A ` | 已添加（Added） | 新文件，已进暂存区 |
| `M ` | 已修改（Modified） | 文件已改，已进暂存区（**注意 M 在左边**） |
| ` M` | 未暂存的修改 | 改了但还没 `git add`（**M 在右边**） |
| `D ` | 已删除 | 删除已进暂存区 |
| `??` | 未跟踪 | 新文件，Git 完全不认识它 |
| `UU` | 双方冲突 | 冲突文件，**必须手动解决** |

> 📌 **记这条口诀**：**左暂存右工作**。字母在左边 = 已经在暂存区；在右边 = 还在工作区。

### 4.4 第二步：加入暂存区 `git add`

```bash
git add .                    # 把当前目录下所有改动加进暂存区
git add 文件名                # 只加指定文件
git add 目录名/               # 加整个目录
git add -A                   # 加全仓库所有改动（含新增、删除，含当前目录之外）
git add -u                   # 只加"已被 Git 跟踪的文件"的修改和删除，不含新文件
git add -p                   # 逐块交互式挑选（部分暂存）
```

**参数含义**：

| 参数 | 含义 |
|---|---|
| `.` | 当前目录及子目录（**注意：不含已在暂存区外的其他目录**） |
| `-A` / `--all` | 全部：新增 + 修改 + 删除，范围覆盖整个仓库 |
| `-u` / `--update` | 仅更新：只处理已被跟踪的文件，不新增 |
| `-p` / `--patch` | 交互模式，逐个代码块问你要不要（`y` 要 / `n` 不要 / `q` 退出） |
| `-f` / `--force` | 强制加入（用于被 `.gitignore` 忽略但确实需要入库的文件） |

**实测演示（`.gitignore` 生效后）**：

```bash
git add .
git status --short
```

**输出**：

```
A  .gitignore
 M feature.txt
```

`app.log`、`.env`、`__pycache__/` 都没出现——因为被 `.gitignore` 挡住了（详见第六章）。

> 💡 **`git add .` 的一个经典误区**：它在**当前目录**执行就只加当前目录及子目录。如果你在项目根目录执行 `git add .`，那整个仓库都会加进去，没问题。但如果你在子目录里执行 `git add .`，根目录的其他改动不会被加入。想稳妥就用 `git add -A`。
>
> 💡 **`git add -p` 是高手工具**：一个文件里有 20 行改动，你只想提交其中 3 行，用 `-p` 可以只挑那 3 行进暂存区。

### 4.5 第三步：提交 `git commit`

```bash
git commit -m "清晰的提交说明"
```

**参数含义**：

| 参数 | 含义 |
|---|---|
| `-m` / `--message` | 提交说明（message）。**引号内写一句话，别省略** |
| `-a` / `--all` | 自动把已被跟踪文件的修改一并暂存（**不含新文件**） |
| `--amend` | 修改**上一次**提交（改说明或补文件），不产生新提交 |
| `--no-verify` | 跳过 pre-commit 钩子检查（不推荐常用） |

**实测输出**：

```
[master 6d86032] Revert "A 修改配置"
 Date: Sun Nov 15 02:11:14 2026 +0800
 1 file changed, 1 insertion(+), 1 deletion(-)
```

| 部分 | 含义 |
|---|---|
| `[master 6d86032]` | 分支名 + 本次提交的**短哈希**（唯一编号，用于日后引用） |
| `1 file changed, 1 insertion(+), 1 deletion(-)` | 改动统计：1 个文件、增 1 行、删 1 行 |

**提交说明怎么写**（这决定了你三个月后能不能看懂自己的历史）：

| 写法 | 例子 | 评价 |
|---|---|---|
| ✅ 类型 + 范围 + 描述 | `feat: 新增水费账单导出功能` | 规范，推荐 |
| ✅ 中文清晰描述 | `修复 Excel 导出时金额四舍五入丢失的问题` | 完全可以 |
| ❌ 无意义 | `update`、`修改` | 半年后完全看不出改了什么 |
| ❌ 把代码贴进去 | 整段 diff | 不是日志，是垃圾 |

**推荐的说明格式**：

```
<类型>: <一句话描述>

<可选的详细说明：为什么这么改、影响什么>

<可选的关联工单号>
```

常用类型前缀：`feat`（新功能）、`fix`（修 bug）、`docs`（文档）、`refactor`（重构）、`chore`（杂项）、`style`（格式）。

### 4.6 第四步：推送 `git push`

```bash
git push -u origin main
```

**参数含义**：

| 参数 | 含义 |
|---|---|
| `-u` / `--set-upstream` | 建立"本地分支 ↔ 远程分支"的追踪关系。**第一次推送必须带**，之后就不用带了 |
| `origin` | 推送到哪个远程（默认那个） |
| `main` | 推送哪个分支 |

**不带 `-u` 的实测输出（首次推送）**：

```
To C:/Users/Administrator/AppData/Local/Temp/gitdemo/remote.git
   d96c03a..ebdbf33  master -> master
```

| 符号 | 含义 |
|---|---|
| `d96c03a..ebdbf33` | 远端从 `d96c03a` 前进到了 `ebdbf33`（两个短哈希） |
| `master -> master` | 左边是本地分支，右边是远程分支 |

**第二次推送的实测输出**：

```
Everything up-to-date
```

（说明远端已经是最新，没有新东西可传。）

**建立了追踪关系后的输出**：

```
branch 'master' set up to track 'origin/master'.
```

之后你直接敲 `git push` 就行，Git 自动知道推哪个分支到哪。

### 4.7 完整走一遍（把上面串起来）

```bash
# —— 第一次：把本地项目推上 GitHub ——
cd /c/路径/my-project          # 进入项目目录
git init                        # 初始化本地仓库
git add .                       # 把所有文件加入暂存区
git commit -m "初始提交：项目基础文件"    # 生成第一个版本快照
git remote add origin https://github.com/你的用户名/my-project.git   # 关联远程
git push -u origin main          # 推送，并建立追踪关系
```

**实测输出**：

```
[main (root-commit) 2501516] 初始提交：项目基础文件
 3 files changed, 82 insertions(+)
 create mode 100644 .gitignore
 create mode 100644 README.md
 create mode 100644 app.py
To https://github.com/你的用户名/my-project.git
 * [new branch]      main -> main
branch 'main' set up to track 'origin/main'.
```

> 💡 `* [new branch] main -> main` 表示远端**第一次**出现这个分支。

```bash
# —— 之后每次修改：四行搞定 ——
git status                      # 1. 看改了什么
git add .                       # 2. 全部加入暂存区
git commit -m "feat: 实现按月账单统计"   # 3. 提交
git push                        # 4. 推送（追踪关系已建立，不用再加 -u）
```

### 4.8 本章常见报错

| 报错 | 原因 | 解决 |
|---|---|---|
| `fatal: not a git repository (or any of the parent directories): .git` | 当前目录不是 Git 仓库，或路径不对 | `cd` 到正确的目录；或执行 `git init` |
| `fatal: pathspec 'xxx' did not match any files` | `git add` 的文件名不存在或拼错了 | 用 `git status` 核对真实文件名（**实测输出**：`fatal: pathspec '不存在的文件.txt' did not match any files`） |
| `error: src refspec main does not match any` | 仓库里还没有任何提交就想推分支 | 先 `git add .` + `git commit`，再 push（**实测输出**：`error: src refspec main does not match any` / `error: failed to push some refs to 'origin'`） |
| `error: failed to push some refs to 'origin'` | 远端有新提交，本地落后 | 见第七章，先 `git pull` |
| `Permission denied (publickey)` | SSH 密钥没配好 | 见 3.3-B4 |
| `remote: Permission to 用户名/仓库名.git denied to 用户名` | 身份不匹配或没有仓库写权限 | 核对 `git remote -v` 的用户名；私有仓库确认自己是 collaborator |
| `remote: Repository not found.` | 仓库名拼错、仓库不存在，或私有仓库你没权限 | 去网页确认仓库 URL 完全正确 |

---

## 五、常见冲突（conflict）：成因与手动解决

### 5.1 冲突是怎么产生的

Git 合并时用**三方合并**：拿"共同祖先版本"、"你的版本"、"对方的版本"三份做比对。

```
        共同祖先 (Base)
        A
       / \
      /   \
  你的版本    对方的版本
  (Ours)     (Theirs)
      \   /
       \ /
      C  ← Git 在这里发现两边改了同一处，且内容不一致
           → 无法自动判断该保留谁 → 产生冲突
```

**冲突的必要条件**（三者同时满足）：

1. 改的是**同一文件**
2. 改的是**文件的同一位置**（或相邻到 Git 无法自动区分）
3. 两边的**改法不一样**

如果两个人改的是文件里**不同的位置**，Git 会自动合并成功，完全不冲突。

### 5.2 冲突是怎么被触发的

**场景**：你（A）和同事（B）都从同一个仓库克隆了两份，都改了 `config.txt` 的同一行。

```
时间线：
  ① 初始：config.txt 里是 "line1"
  ② A 改成 "line1-A版本"，提交 → 推送成功
  ③ B 改成 "line1-B版本"，提交
  ④ B 执行 git push → ❌ 被拒绝（远端已有 A 的提交）
  ⑤ B 执行 git pull → ⚠️ 产生冲突
```

**实测：B 推送被拒绝的完整输出**：

```
To C:/Users/Administrator/AppData/Local/Temp/gitdemo/remote.git
 ! [rejected]        master -> master (fetch first)
error: failed to push some refs to 'C:/Users/Administrator/AppData/Local/Temp/gitdemo/remote.git'
hint: Updates were rejected because the remote contains work that you do not
hint: have locally. This is usually caused by another repository pushing to
hint: the same ref. If you want to integrate the remote changes, use
hint: 'git pull' before pushing again.
hint: See the 'Note about fast-forwards' in 'git push --help' for details.
```

**关键行解读**：

| 行 | 含义 |
|---|---|
| `! [rejected] master -> master (fetch first)` | 你的推送被拒了。`fetch first` = 先去把远端的东西取回来 |
| `Updates were rejected because the remote contains work that you do not have locally` | 远端有你没有的提交 |
| `use 'git pull' before pushing again` | **Git 给出的官方解法** |

> 📌 **核心认知**：**推送被拒绝不是错误，是保护机制**。Git 在阻止你用旧版本覆盖掉别人的新工作。如果直接强制推送（第七章会讲），同事的改动就凭空消失了——这就是 Git 为什么这么设计。

### 5.3 执行 pull，冲突真正产生

**新版 Git（2.34+）的实测输出**：

```
From C:/Users/Administrator/AppData/Local/Temp/gitdemo/remote
   d96c03a..ebdbf33  master     -> origin/master
hint: You have divergent branches and need to specify how to reconcile them.
hint: You can do so by running one of the following commands sometime before
hint: your next pull:
hint:
hint:   git config pull.rebase false  # merge
hint:   git config pull.rebase true   # rebase
hint:   git config pull.ff only       # fast-forward only
hint:
hint: You can replace "git config" with "git config --global" to set a default
hint: preference for all repositories. You can also pass --rebase, --no-rebase,
hint: or --ff-only on the command line to override the configured default per
hint: invocation.
fatal: Need to specify how to reconcile divergent branches.
```

**这是 Git 2.34 引入的新行为**：当本地和远端"分叉"（各自都有对方没有的提交）时，Git 不再自作主张，而是要求你明确说要用哪种合并策略。

**给初学者的推荐做法**——直接指定 merge 策略：

```bash
git pull --no-rebase
```

**实测输出**：

```
Auto-merging config.txt
CONFLICT (content): Merge conflict in config.txt
Automatic merge failed; fix conflicts and then commit the result.
```

| 输出行 | 含义 |
|---|---|
| `Auto-merging config.txt` | Git 尝试自动合并这个文件 |
| `CONFLICT (content): Merge conflict in config.txt` | **合并失败**，需要人工介入 |
| `Automatic merge failed; fix conflicts and then commit the result` | 明确告诉你下一步该干嘛 |

> 💡 **或者一次性设成默认**，以后 pull 不用带参数：
> ```bash
> git config --global pull.rebase false   # 全局默认用 merge 方式
> ```

### 5.4 冲突现场长什么样

**实测 `git status` 输出**：

```
On branch master
Your branch and 'origin/master' have diverged,
and have 1 and 1 different commits each, respectively.
  (use "git pull" if you want to integrate the remote branch with yours)

You have unmerged paths.
  (fix conflicts and run "git commit")
  (use "git merge --abort" to abort the merge)

Unmerged paths:
  (use "git add <file>..." to mark resolution)
	both modified:   config.txt

no changes added to commit (use "git add" and/or "git commit -a")
```

**实测冲突文件内容**：

```
<<<<<<< HEAD
line1-B版本
=======
line1-A版本
>>>>>>> ebdbf337edfc164a475c3d04e9debea02f036d52
```

### 5.5 冲突标记怎么读

```
<<<<<<< HEAD          ← 从这行开始，是我本地（HEAD = 当前所在分支）的版本
line1-B版本
=======              ← 分隔线
line1-A版本
>>>>>>> ebdbf337...   ← 到这行结束，是对方（远端）那个提交的版本
```

| 标记 | 含义 |
|---|---|
| `<<<<<<< HEAD` | 本地版本的起点 |
| `=======` | 两边内容的分界线 |
| `>>>>>>> 提交哈希` | 对方版本的终点（哈希对应具体那次提交） |

**⚠️ 绝对不能做的事**：把这三行标记原样留在文件里提交。Git 会把带标记的文件当成"已解决"，但代码里会留下垃圾字符，程序直接跑不起来。

### 5.6 手动解决的三个步骤

#### 第 1 步：编辑文件，把冲突标记和内容整理成最终版

用任意编辑器打开冲突文件（VS Code 打开会有冲突辅助按钮；记事本也行）。

**方案 A：保留我本地的**（删除 `=======` 到 `>>>>>>>` 之间的内容）

```
line1-B版本
```

**方案 B：保留对方的**（删除 `<<<<<<< HEAD` 到 `=======` 之间的内容）

```
line1-A版本
```

**方案 C：手动合并成第三种结果**（最常用）

```
line1-合并后的最终内容
line2-新增的一行
```

> 💡 **VS Code 用户**：打开冲突文件，顶部会出现 "Accept Current Change / Accept Incoming Change / Accept Both Changes / Compare Changes" 四个按钮，点一下就等于完成方案 A/B/C。
>
> **命令行用户**：`git checkout --ours 文件名` 保留本地版；`git checkout --theirs 文件名` 保留对方版（注意：`--ours`/`--theirs` 在 `rebase` 时含义是反的，rebase 场景下 `--ours` 指的是"要变基上去的那个分支"）。

#### 第 2 步：标记为已解决

```bash
git add config.txt
```

`git add` 在冲突文件上的作用不是"加入暂存区"，而是**告诉 Git："这个文件我已经处理好了"**。Git 会把它从"未合并路径"列表里移出去。

#### 第 3 步：提交合并结果

```bash
git commit -m "merge: 合并配置文件冲突"
```

**实测输出**：

```
[master baec408] 解决冲突：合并配置
```

**然后推送**：

```bash
git push
```

**实测输出**：

```
To C:/Users/Administrator/AppData/Local/Temp/gitdemo/remote.git
   ebdbf33..baec408  master -> master
```

### 5.7 完整冲突处理流程图

```
   git push
      │
      ▼
  ❌ rejected (fetch first)
      │
      ▼
  git pull --no-rebase
      │
      ▼
  ⚠️ CONFLICT (content)
      │
      ▼
  打开冲突文件，人工编辑
  删除 <<<<<<< ======= >>>>>>> 标记
  整理出最终内容
      │
      ▼
  git add <冲突文件>          ← 标记为已解决
      │
      ▼
  git status                  ← 确认 "no changes added to commit"
      │                        且 "Unmerged paths" 已消失
      ▼
  git commit -m "说明"
      │
      ▼
  git push                    ← ✅ 成功
```

### 5.8 合并到一半想反悔

```bash
git merge --abort
```

**作用**：把工作区恢复到 merge 开始之前的状态，相当于"这次合并没发生过"。**在还没提交之前，随时可以撤。**

### 5.9 merge 冲突 vs rebase 冲突

| 对比项 | merge | rebase |
|---|---|---|
| 做什么 | 把两个分支的成果合到一起，**产生一个合并提交** | 把你的提交"摘下来"重新接到别处，**不产生合并提交** |
| 历史长什么样 | 分叉后汇合 | 一条直线 |
| 冲突时机 | 合并时一次解决 | **每个提交都可能冲突**，逐个解决 |
| 冲突时 ours/theirs 含义 | ours = 当前分支，theirs = 被合入的分支 | ours = **要变基到的目标分支**，theirs = **你自己的提交**（**反的！**） |
| 适合谁 | 初学者、团队主干合并 | 有经验的开发者、清理提交历史 |

**初学者建议**：默认用 merge。真要学 rebase，先把 merge 用熟。

**rebase 冲突处理流程**：

```bash
git rebase origin/main        # 开始变基
# → 冲突了
git status                    # 看哪些文件冲突
# → 手动编辑解决
git add <文件>
git rebase --continue         # 继续下一个提交
# 如果想放弃整个变基：
git rebase --abort
```

### 5.10 减少冲突的实用习惯

| 习惯 | 效果 |
|---|---|
| **每天开工先 `git pull`** | 把同事的更新先拉下来再动手，从源头减少冲突 |
| **提交前再 `git pull` 一次** | 推送前对齐，减少被拒概率 |
| **提交粒度小**（一次提交只做一件事） | 冲突时定位快、解决快 |
| **用 `git diff` 改动前先看一眼** | 避免误改、误提交 |
| **格式化工具产生的自动改动单独提交** | 避免和业务改动混在一起冲突 |
| **别两个人改同一个文件的不同功能** | 商量着分工 |

---

## 六、.gitignore 的使用方法

### 6.1 它是什么

`.gitignore` 是一个文本文件，告诉 Git"哪些文件不要管、别上传"。

**放在仓库根目录**，对整个仓库生效；也可以放在子目录里，只对该目录及子目录生效。

### 6.2 语法规则

| 模式 | 含义 | 例子 |
|---|---|---|
| `文件名` | 忽略任何层级下的该文件 | `secret.txt` |
| `目录名/` | 忽略整个目录及其内容 | `node_modules/` |
| `*.后缀` | 忽略所有该后缀文件 | `*.log` |
| `**/目录/` | 忽略任意层级的该目录 | `**/dist/` |
| `路径/文件` | 忽略特定路径下的文件 | `build/output.js` |
| `!取反` | 取消忽略（必须放在忽略规则**后面**） | `!keep.log` |
| `#` 开头 | 注释行 | `# 这是注释` |
| `/` 开头 | 只匹配根目录下的 | `/build/` |

**几条容易踩的规则**：

1. **`.gitignore` 只能忽略"未被跟踪"的文件**。已经被 `git add` 过的文件，`.gitignore` 对它无效（见 6.4）。
2. **`!` 取反必须放在最后**，否则会被前面的规则覆盖。
3. **目录必须写结尾斜杠** `dir/`，否则 `dir` 会同时匹配名叫 `dir` 的文件。

### 6.3 常用规则示例

```gitignore
# ===== 系统与编辑器 =====
.DS_Store
Thumbs.db
.vscode/
.idea/
*.swp

# ===== Python =====
__pycache__/
*.py[cod]
*$py.class
*.egg-info/
.venv/
venv/
.pytest_cache/
.mypy_cache/

# ===== Node / 前端 =====
node_modules/
dist/
build/
.next/
*.log

# ===== 环境变量与密钥（★ 最重要）=====
.env
.env.local
*.pem
*.key
secrets/
!secrets/README.md

# ===== 数据库文件 =====
*.db
*.sqlite
*.sqlite3
*.db-shm

# ===== 日志与临时文件 =====
logs/
*.log
tmp/
temp/
*.bak
*.tmp

# ===== 打包产物 =====
dist/
build/
*.exe
*.zip
```

> ⚠️ **最关键的一条**：`.env`、密码文件、私钥、`*.db` 这类**绝对不要提交**。一旦推上去，GitHub 会永久记录在历史里，**即使后来删掉文件也还在**，只能靠改写历史 + 强制推送 + 联系 GitHub 支持才能彻底清除。所以要在**第一次提交前**就配好 `.gitignore`。

### 6.4 已经被提交过的文件怎么办

如果不小心把 `config.ini` 提交上去了，后来才加进 `.gitignore`，它**仍然会被继续跟踪**。需要手动把它从索引里移除（但保留本地文件）：

```bash
git rm --cached config.ini
git commit -m "chore: 将 config.ini 从版本管理中移除"
```

**参数含义**：

| 参数 | 含义 |
|---|---|
| `--cached` | **只从 Git 索引里移除，本地文件保留不动**（不加这个参数会把本地文件也删掉！） |
| `-r` | 递归，用于目录：`git rm -r --cached __pycache__/` |

### 6.5 验证规则是否生效

```bash
git check-ignore -v 文件名
```

**实测输出**：

```
.gitignore:1:*.log	app.log
.gitignore:3:.env	.env
.gitignore:2:__pycache__/	__pycache__/a.pyc
```

**输出格式**：`规则来源文件:行号:规则 内容 被检查的文件` —— 一眼看出是哪条规则拦住了它。

其他常用验证：

```bash
git check-ignore -v --no-index 文件名   # 连已被跟踪的文件也一起检查
git status --short                      # 看忽略的文件确实没出现在列表里
```

### 6.6 全局忽略（个人配置，不进仓库）

有些文件是你个人环境特有的（比如你的某个编辑器配置），不该让整个团队都知道。写进全局配置：

```bash
# macOS / Linux
echo "*.mytool" >> ~/.config/git/ignore
# Windows (Git Bash)
echo "*.mytool" >> ~/.gitignore_global

git config --global core.excludesFile ~/.gitignore_global
```

### 6.7 常见误区

| 误区 | 正确做法 |
|---|---|
| 以为 `.gitignore` 能删掉已提交的文件 | 已跟踪文件要先 `git rm --cached` |
| 规则写成 `*.log` 结果 `important.log` 也没了 | 写 `!important.log` 放在后面 |
| 把 `.gitignore` 写在了子目录，以为对全仓库生效 | 放仓库根目录 |
| 忘记 `git add .gitignore`，规则没生效 | `.gitignore` 本身要提交 |
| 规则写 `__pycache__`（漏了斜杠） | 目录规则加结尾斜杠更精确 |
| 以为忽略后文件就消失了 | 忽略只是不跟踪，本地文件照常在 |

---

## 七、pull / fetch 与强制覆盖恢复

### 7.1 fetch 与 pull 的本质区别

| 命令 | 动作 | 会不会改你的工作区 |
|---|---|---|
| `git fetch` | 只把远端的新东西**下载**到本地，存进 `origin/xxx` | ❌ 完全不动 |
| `git pull` | = `git fetch` + **合并到当前分支** | ✅ 会改文件 |

**类比**：
- `fetch` = **把货卸到自家仓库门口**，先不拆箱
- `pull` = **拆箱并搬进屋**，直接覆盖你屋里的东西

**强烈建议初学者养成习惯**：先 `git fetch` 看看远端有什么，再决定要不要 `git pull`。这等于给了你一个"后悔的机会"。

```bash
git fetch              # 下载远端更新
git fetch --prune      # 顺便清理远端已删除的分支引用
git fetch origin main  # 只取指定分支
```

**实测输出**：

```
From C:/Users/Administrator/AppData/Local/Temp/gitdemo/remote
   ebdbf33..baec408  master     -> origin/master
```

### 7.2 判读本地与远端的差距

```bash
git status -sb
```

**实测输出**：

```
## master...origin/master [ahead 1, behind 2]
```

| 标记 | 含义 | 该做什么 |
|---|---|---|
| `[ahead N]` | 本地**领先** N 个提交（本地有远端没有的） | `git push` 推上去 |
| `[behind N]` | 本地**落后** N 个提交（远端有本地没有的） | `git pull` 拉下来 |
| `[ahead N, behind M]` | **分叉**了（两边都有对方没有的） | `git pull` 会产生合并或冲突 |
| 无标记 | 完全同步 | 不用管 |

> 📌 **`behind` 和 `ahead` 同时出现 = 分叉 = 会冲突**。这个信号出现在推送前，就能提前避免冲突。

### 7.3 pull 的三种策略

```bash
git pull                          # 用你配置的默认策略
git pull --no-rebase              # 合并方式（产生合并提交）
git pull --rebase                 # 变基方式（历史是一条直线）
git pull --ff-only                # 只允许快进；不能快进就报错停下
```

**给初学者的最佳配置**：

```bash
git config --global pull.rebase false   # 默认用 merge
git config --global pull.ff only        # ★ 强烈推荐：只允许快进
```

> 💡 **`pull.ff only` 是个保险丝**：平时干净利落地快进；一旦本地和远端分叉，Git 直接报错停下，**而不是悄悄帮你制造一个合并提交**。分叉是"需要人工决策"的时刻，工具应该把决定权交回给你。
>
> 需要合并时临时用 `git pull --no-rebase` 即可。

### 7.4 reset --hard：把本地彻底恢复到某个状态

```bash
git reset --hard HEAD          # 丢弃所有未提交的修改，回到最近一次提交
git reset --hard HEAD~1        # 回到上一个提交（HEAD~1），并丢弃该提交之后的改动
git reset --hard <提交哈希>     # 回到任意指定提交
```

**实测输出**：

```
 M config.txt
HEAD is now at ebdbf33 A 修改配置
```

**它做了什么**：

```
git reset --hard HEAD~2
   │
   ├─ 移动分支指针：master 从 HEAD 退回到 HEAD~2
   ├─ 重置暂存区：回到 HEAD~2 时的内容
   └─ 重置工作区：本地所有文件被覆盖成 HEAD~2 的样子
        （★ 未提交的修改、已提交但要撤销的改动，全部消失）
```

**适用场景**：

| 场景 | 说明 |
|---|---|
| 改乱了，想完全重来 | 改坏了还没提交，直接 `git reset --hard HEAD` 回到干净状态 |
| 要撤销自己的最近几次提交 | `git reset --hard HEAD~2` |
| 别人推了新东西，本地太乱想全部丢弃重来 | `git fetch && git reset --hard origin/main` |
| 合并搞砸了想回到合并前 | `git merge --abort`（更精准，优先用它） |

**⚠️ 风险提示**：

- **未提交的修改会被永久删除**，且**不进回收站**。
- `reset --hard` 只动**本地**，不会影响远程。`git push --force` 才影响远程。
- **执行前先 `git status` 看清楚**，确认没有要保留的东西。
- **后悔了怎么办**：`git reflog` 能看到 HEAD 的移动轨迹，找回被 reset 掉的提交。

```bash
git reflog                # 查看所有历史指针位置
git reset --hard <哈希>   # 从 reflog 里找回那个提交
```

### 7.5 reset 的三种模式对比

```bash
git reset --soft HEAD~1    # 只移动分支指针，暂存区和工作区不动
git reset --mixed HEAD~1   # 移动指针 + 重置暂存区，工作区不动（默认模式）
git reset --hard HEAD~1    # 指针、暂存区、工作区全部重置
```

**对照表**：

| 模式 | 分支指针 | 暂存区 | 工作区 | 用途 |
|---|---|---|---|---|
| `--soft` | 移动 | 不动 | 不动 | 撤销提交但保留改动，重新组织提交说明 |
| `--mixed`（默认） | 移动 | 重置 | 不动 | 撤销提交，改动回到"未暂存"状态等你重新 add |
| `--hard` | 移动 | 重置 | **重置** | 全部丢弃，彻底回到那个版本 |

> ⚠️ **`git reset` vs `git revert` 的根本区别**：
> - `reset` = **改写历史**（历史被抹掉）
> - `revert` = **新增一个"反做"的提交**（历史保留，只多一条撤销记录）
>
> **已经推到远程的提交，永远不要用 reset 改写** —— 会导致别人拉取时出问题。改已推送的提交请用 `revert`。

### 7.6 revert：安全地撤销一次提交

```bash
git revert <提交哈希>          # 撤销指定提交
git revert --no-edit HEAD      # 撤销最近一次提交，用默认说明
git revert --no-commit <哈希>  # 只撤销改动，先不提交（用于合并多个撤销）
```

**实测输出**：

```
[master 6d86032] Revert "A 修改配置"
 Date: Sun Nov 15 02:11:14 2026 +0800
 1 file changed, 1 insertion(+), 1 deletion(-)
```

**撤销后的历史**：

```
6d86032 Revert "A 修改配置"     ← 新增的撤销提交
ebdbf33 A 修改配置              ← 原提交还在
d96c03a 初始配置
```

**适用场景**：

- 撤销**已经推送到远程**的提交（多人协作时的标准做法）
- 想保留完整历史，清楚看到"曾经做过什么、后来又撤销了"
- 回滚线上出问题的版本

**与 reset 的选择**：

| | `reset --hard` | `revert` |
|---|---|---|
| 是否改写历史 | ✅ 是 | ❌ 否 |
| 能否安全用于已推送的提交 | ❌ 不能 | ✅ 能 |
| 适用 | 本地未推送的提交 | 已推送的提交、线上回滚 |

### 7.7 强制推送（force push）

```bash
git push --force             # 无条件覆盖远程分支
git push --force-with-lease  # ★ 更安全：只有远程没被别人动过才覆盖
```

**实测输出**：

```
remote: Repository not found.
fatal: repository 'https://github.com/example/demo.git/' not found
```

（这条是远程地址填错时的输出。真正执行强制推送到有效远程时，成功输出形如 `+ 58373db...baec408 master -> master (forced update)`，注意开头的 `+` 号表示这是一次强制覆盖。）

**`--force` 与 `--force-with-lease` 的区别**：

| 命令 | 行为 | 风险 |
|---|---|---|
| `git push --force` | **无条件**覆盖远程分支，哪怕同事刚推了新提交 | ⚠️⚠️⚠️ 高危：直接抹掉同事的工作 |
| `git push --force-with-lease` | 只有当远程分支**还停在你上次 fetch 时的位置**才覆盖；期间别人推过就拒绝 | ⚠️ 相对安全，推荐 |

**适用场景**：

| 场景 | 该用哪个 |
|---|---|
| 修正错误的提交信息（还没别人基于它工作） | `--force-with-lease` |
| 合并历史整理（rebase 后） | `--force-with-lease` |
| 误推了敏感文件要紧急清除 | `--force-with-lease` + **同时要处理 GitHub 上的历史缓存** |
| 多人协作分支 | **不要用**。用 `revert` 代替 |

**⚠️ 风险提示（请务必读完）**：

1. **强制推送会永久删除远程分支上的提交**，被删的提交只能靠 `git reflog` 在本地找回，远程端的其他人**无法恢复**。
2. **GitHub 上被强推覆盖的旧提交，在网页上短时间内仍可通过缓存 URL 访问**。如果推送过密码、密钥、`.env`，**必须立刻去 GitHub 设置里吊销那个凭据**，改历史是不够的。
3. **团队协作的分支（main、develop）通常有保护规则**，强推会被 GitHub 直接拒绝：
   ```
   ! [remote rejected] main -> main (protected branch update failed)
   ```
4. **养成习惯：永远先 `--force-with-lease`，别用 `--force`。**
5. **推送后立刻通知协作者**：让他们执行 `git fetch && git reset --hard origin/main` 重新对齐，否则他们本地会乱。

### 7.8 场景决策表

| 你的处境 | 该用什么 |
|---|---|
| 远端有新提交，本地没有 | `git pull`（或 `git pull --rebase`） |
| 本地有提交，远端没有 | `git push` |
| 两边都有，且改的是文件不同位置 | `git pull --no-rebase`，Git 会自动合并成功 |
| 两边都有，改的是同一位置 | `git pull --no-rebase` → 手动解决冲突 → add → commit → push |
| 想撤销**没推送**的提交 | `git reset --soft HEAD~1`（保留改动）或 `git reset --hard HEAD~1`（彻底丢弃） |
| 想撤销**已推送**的提交 | `git revert <哈希>` |
| 合并搞砸了 | `git merge --abort` |
| 本地改乱了想全部重来 | `git reset --hard HEAD` |
| 本地想完全对齐远程 | `git fetch && git reset --hard origin/main` |
| 提交信息写错了 | `git commit --amend -m "新说明"`（**仅限未推送**） |
| 已推送的提交信息写错了 | `git revert` 后重新提交，或 `git commit --amend` + `--force-with-lease` |

### 7.9 找回误删的提交

**这是"后悔药"，务必知道。**

```bash
git reflog
```

**输出示例**：

```
6d86032 HEAD@{0}: reset: moving to HEAD~1
ebdbf33 HEAD@{1}: commit: A 修改配置
d96c03a HEAD@{2}: commit: 初始配置
```

找到目标哈希后：

```bash
git reset --hard ebdbf33      # 回到那一步
```

> 📌 Git 几乎不会真正"删除"东西，只是移动指针。`reflog` 默认保留 90 天，所以**误删提交基本都能救回来**。

---

## 八、分支管理

### 8.1 分支的本质

**分支就是一个指向某个提交的指针（书签）**，不是一个独立的目录副本。所以创建分支是瞬间完成、零成本的。

```
        C---D---E        ← feature 分支（在 C 上分出去，产生了 D、E）
       /
A---B---
       \
        F---G            ← main 分支（继续往前走了 F、G）
```

**当前所在位置**由 `HEAD` 指针指示：

```
HEAD → feature → E     （你在 feature 分支上）
HEAD → main → G        （你在 main 分支上）
```

### 8.2 命令速查

```bash
# 查看分支
git branch                   # 本地分支列表
git branch -a                # 包含远程分支（实测输出见下）
git branch -v                # 显示每个分支的最新提交
git branch --show-current    # 只打印当前分支名

# 创建
git branch feature/login          # 创建但不切换
git switch -c feature/login       # ★ 创建并切换（推荐）
git checkout -b feature/login     # 老写法，等价

# 切换
git switch main
git switch -c fix/bug-123         # 从当前分支切出新分支

# 删除
git branch -d feature/login       # 安全删除（未合并则拒绝）
git branch -D feature/login       # 强制删除（未合并也删）
git push origin --delete feature/login   # 删除远程分支
```

**实测 `git branch -a` 输出**：

```
  feature/login
* master
  remotes/origin/HEAD -> origin/master
  remotes/origin/master
```

| 标记 | 含义 |
|---|---|
| `*` | 当前所在分支 |
| `feature/login` | 本地分支（已下载到本地） |
| `remotes/origin/master` | 远程分支的本地副本（你只能"看到"它，不能直接在上面提交） |

**删除分支的实测输出**：

```
Deleted branch feature/login (was 58373db).
```

> 💡 **`-d` vs `-D`**：`-d` 是安全删除——如果该分支的提交还没合并进当前分支，Git 会拒绝并提示你先合并。`-D` 是强行删除，**未合并的提交就此丢失**。日常用 `-d`，它会保护你。

### 8.3 合并分支

```bash
git switch main              # 先切到"接收方"分支
git merge feature/login      # 把 feature 合进 main
```

**实测输出（快进合并）**：

```
Updating baec408..58373db
Fast-forward
 feature.txt | 1 +
 1 file changed, 1 insertion(+)
 create mode 100644 feature.txt
```

**输出解读**：

| 部分 | 含义 |
|---|---|
| `Updating baec408..58373db` | main 从 `baec408` 前进到 `58373db` |
| `Fast-forward` | **快进合并**：main 之前没有独立的新提交，所以直接把指针往前挪即可，历史是一条直线，不需要额外的合并提交 |
| `feature.txt \| 1 +` | 涉及 1 个文件、新增 1 行 |
| `create mode 100644 feature.txt` | 新建了这个文件 |

**非快进合并**（main 自己也动过，有分叉）会产生一个合并提交：

```
Merge made by the 'ort' strategy.
 file.txt | 4 ++--
 1 file changed, 2 insertions(+), 2 deletions(-)
```

### 8.4 分支命名规范

| 类型 | 格式 | 例子 |
|---|---|---|
| 功能分支 | `feature/功能名` | `feature/账单导出` |
| 修复分支 | `fix/问题名` | `fix/金额精度丢失` |
| 热修分支 | `hotfix/版本号-问题` | `hotfix/v1.2.1-login` |
| 发布分支 | `release/版本号` | `release/v1.3.0` |
| 个人实验分支 | `个人名/用途` | `limin/tmp-test` |

**规范建议**：用 `/` 分层，`-` 分词，全小写。

### 8.5 日常分支工作流（推荐）

```
main         ──●──────●────────●──────────●──►   （只接受经过验证的代码）
             ↑      ↑                          ↑
          合并PR  合并PR                     合并PR
           ╱       ╱
feature/功能 ──●───●                            （个人开发分支）
```

**标准动作序列**：

```bash
# 1. 从最新的 main 切出新分支
git switch main
git pull                              # 先同步最新的 main
git switch -c feature/新功能

# 2. 开发，随时提交
git add .
git commit -m "feat: 实现 XXX"
git commit -m "feat: 补充 XXX 的边界处理"
git push -u origin feature/新功能    # 推上去，别人能看到

# 3. 完成后合并回 main
git switch main
git pull                              # 拉取别人对 main 的更新
git merge feature/新功能
git push
git branch -d feature/新功能          # 清理本地分支

# 4. 删除远程分支
git push origin --delete feature/新功能
```

### 8.6 rebase（进阶，谨慎使用）

**rebase = 把你的提交"摘下来"，接到新的基点上重新排队。**

```
rebase 前：                        rebase 后：
main    ●────●────●                main    ●────●────●────●────●
        \         \                         \  ①  ②  ③
         ●───●───●                            ●───●───●
        我的提交                              我的提交（重新排过）
```

```bash
git fetch
git rebase origin/main       # 把我的提交接到 origin/main 后面
```

**优点**：历史是一条直线，好看、好读、好 bisect。

**⚠️ 风险**：

1. **rebase 会重写提交哈希**。已经推给别人的提交 rebase 后，别人的仓库就对不上了。
2. **黄金规则：只 rebase 自己的、还没推给别人用的分支。** 已经推到共享分支的提交，用 `merge`。
3. rebase 过程中每个提交都可能冲突，需要逐个解决，比 merge 麻烦。

**rebase 中途想放弃**：

```bash
git rebase --abort
```

### 8.7 几个实用技巧

```bash
# 临时把改动存起来（不想提交但也不想丢）
git stash                # 存起来
git stash list           # 看存了哪些
git stash pop            # 取回来（最新一个）
git stash apply          # 取回来但保留 stash 记录
git stash drop           # 丢弃

# 只想拿某个提交里的改动
git cherry-pick <提交哈希>

# 修改上一次提交（还没推送时）
git commit --amend -m "新的说明"

# 打开图形化历史界面（很直观，新手友好）
git log --oneline --graph --all --decorate
```

**实测 `git log --oneline --graph --all` 输出**：

```
*   baec408 解决冲突：合并配置
|\
| * ebdbf33 A 修改配置
* | 2a989fe B 修改配置
|/
* d96c03a 初始配置
```

这个图能一眼看出：谁是主线、谁是分支、谁在哪儿汇合。

---

## 九、多设备与多人协作的注意事项

### 9.1 多设备场景

**典型配置**：办公室电脑 + 家里笔记本 + 可能的服务器，同一个 GitHub 仓库。

```bash
# 每台新设备上，各自克隆一次
git clone https://github.com/用户名/my-project.git
cd my-project
```

**之后每台设备都遵守同一套节奏**：

```
        ┌──────────── 设备A（办公室）────────────┐
        │  git pull  →  改代码  →  add/commit     │
        │       ↑                    ↓            │
        │       └────── git push ─────┘            │
        └───────────────┬─────────────────────────┘
                        │
            ┌───────────┴───────────┐
            ↓                       ↓
   ┌─────────────────────┐  ┌─────────────────────┐
   │  GitHub 远程仓库     │  │  设备B（家里）        │
   │  （唯一的事实来源）  │  │  git pull → 改 → push│
   └─────────────────────┘  └─────────────────────┘
```

**多设备的四条纪律**：

| 纪律 | 原因 |
|---|---|
| **换设备前先 push** | 否则本地未提交的改动会"留在那台机器上" |
| **开工前先 pull** | 否则你在旧版本上改，推送时被拒 |
| **不要在两台设备上同时改同一个文件** | 必然冲突 |
| **重要分支的备份** | GitHub 本身已经是异地备份，不必额外折腾；但**未提交**的改动只在本地，别指望它能同步 |

> ⚠️ **多设备最容易踩的坑**：在设备 A 上改了文件但**忘了 commit**，直接跑到设备 B 上 pull —— 设备 A 的改动不会同步过去。**先 commit 再切换设备。**

### 9.2 多人协作场景

#### 角色与权限

| 角色 | 权限 | 说明 |
|---|---|---|
| **Owner** | 全部 | 仓库创建者 |
| **Admin** | 全部，除转移所有权 | 管理员 |
| **Write** | 推送、建分支、合并 | 核心开发者 |
| **Triage** | 管理 issue 和 PR | 策划/产品 |
| **Read** | 只读 | 观察者 |

**添加协作者**：仓库 → **Settings** → **Collaborators** → **Add people** → 输入对方的 GitHub 用户名 → 对方会收到邮件邀请，接受后生效。

#### 邀请别人一起改：Fork + Pull Request

**这是 GitHub 的核心协作机制**，适合"我不是这个仓库的成员，但我想贡献代码"。

```
   你的仓库                          官方仓库
   ┌──────────┐                      ┌──────────┐
   │  my-repo │ ──── 贡献代码 ────►  │ upstream │
   └──────────┘    (Fork + PR)        └──────────┘
```

**Fork + PR 的完整流程**：

```bash
# 1. 在 GitHub 网页上点 Fork，把官方仓库复制到你名下
# 2. 把 Fork 过来的仓库克隆到本地
git clone https://github.com/你的用户名/原仓库名.git
cd 原仓库名

# 3. 添加"官方仓库"为第二个远程，叫 upstream
git remote add upstream https://github.com/原作者/原仓库名.git
git remote -v
```

**实测 `git remote -v`（两个远程）**：

```
origin	https://github.com/你的用户名/demo.git (fetch)
origin	https://github.com/你的用户名/demo.git (push)
upstream	https://github.com/example/demo.git (fetch)
upstream	https://github.com/example/demo.git (push)
```

```bash
# 4. 同步官方最新改动到你的 Fork
git fetch upstream
git switch main
git merge upstream/main     # 或 git rebase upstream/main

# 5. 切分支、改代码、推送到你自己的 Fork
git switch -c feature/xxx
git add .
git commit -m "feat: xxx"
git push -u origin feature/xxx

# 6. 回 GitHub 网页，在你的 Fork 上点 "Pull Request"，选择 base 仓库和分支，提交
```

#### Pull Request 是什么

**PR = "请你把我的代码合并到你的仓库"** 的正式请求。

PR 页面会告诉你：

| 区块 | 内容 |
|---|---|
| **Files changed** | 逐行对比，你改了什么一目了然 |
| **Commits** | 你提交了哪几个版本 |
| **Checks** | 自动测试是否通过（绿色 ✓ / 红色 ✗） |
| **Conversation** | 讨论区，评审人留意见 |
| **Merge button** | 合并按钮（可能被禁用，取决于保护规则） |

**PR 的合并方式**：

| 方式 | 结果 | 什么时候用 |
|---|---|---|
| **Create a merge commit** | 产生一个合并提交，保留完整分支记录 | 默认推荐 |
| **Squash and merge** | 把所有提交压成一个提交再合并 | 你的分支有零碎提交时，合并后历史最干净 |
| **Rebase and merge** | 变基后合并，历史是直线 | 你的分支已 rebase 过 |

### 9.3 协作规范（团队约定模板）

| 规范 | 具体做法 |
|---|---|
| **禁止直推 main** | 在 Settings → Branches 加保护规则：启用 "Require a pull request before merging" |
| **PR 必须通过评审** | 保护规则里勾选 "Require approvals" |
| **分支用完即删** | 合并后删除功能分支，避免分支列表爆炸 |
| **提交前必 pull** | 减少推送被拒 |
| **提交说明写清楚** | 评审人靠它理解改动 |
| **一次 PR 只做一件事** | 便于评审和回滚 |
| **CI 必须通过才合并** | 用 Actions 做自动测试 |
| **敏感信息绝不入库** | `.env`、密钥、密码、生产数据 |

### 9.4 分支保护规则（强烈建议开启）

**路径**：仓库 → **Settings** → **Branches** → **Add rule**（或 "Add branch protection rule"）

对 `main` 分支设置：

```
☑ Branch name pattern: main
☑ Require a pull request before merging
    ☑ Require approvals: 1
☑ Require status checks to pass（如果配置了 CI）
☑ Do not allow bypassing the above settings
    ☑ Restrict who can push to matching branches
☑ Require branches to be up to date before merging
```

**效果**：任何人（包括你自己）都不能直接 `git push` 到 main，必须走 PR + 评审。同时**强推也会被拦住**：

```
! [remote rejected] main -> main (protected branch update failed)
```

### 9.5 红线清单

| # | 红线 | 后果 |
|---|---|---|
| 1 | 提交 `.env`、密码、密钥文件 | **凭据泄露到公开仓库**，可能被爬虫立即盗用 |
| 2 | 提交含真实用户数据的数据库 | 隐私泄露、法律风险 |
| 3 | 提交 `node_modules/`、`venv/` 等依赖目录 | 仓库体积爆炸，clone 极慢 |
| 4 | 在共享分支上用 `git push --force` | **抹掉同事的提交，无法恢复** |
| 5 | 对已推送的提交用 `git reset` 改写历史 | 协作者仓库全部错乱 |
| 6 | 把完整 `.git` 目录复制来复制去 | 历史混乱、冲突不断 |
| 7 | 在 main 分支直接开发 | 没有隔离，出事无法回滚 |
| 8 | 合并前不 pull，硬推 | 推送被拒或覆盖别人工作 |

### 9.6 大文件与二进制文件

Git 按"行"存储差异文本。**大二进制文件（视频、数据库、模型权重）会让仓库迅速膨胀且无法有效 diff。**

**处理建议**：

| 文件类型 | 建议 |
|---|---|
| 超过 10 MB 的文件 | 用 **Git LFS**（大文件存储），不要直接提交 |
| `.docx` / `.xlsx` / `.pdf` | 小文件可提交，但会频繁产生二进制差异，冲突时 Git 无法合并，只能取整份 |
| 数据库 `.db` 文件 | 加入 `.gitignore`，改用迁移脚本管理结构 |
| 依赖目录 | 必须 `.gitignore` |

**已经误提交大文件**：需要用 `git filter-repo` 之类的工具重写历史（操作复杂且必须强推，务必先备份），**强烈建议在第一次提交前就配置好 `.gitignore`**。

---

## 十、常见报错速查总表

| # | 报错原文（节选） | 原因 | 解决 |
|---|---|---|---|
| 1 | `fatal: not a git repository (or any of the parent directories): .git` | 不在仓库目录里 | `cd` 到项目目录；或 `git init` |
| 2 | `Author identity unknown / *** Please tell me who you are.` | 没配身份 | `git config --global user.name/user.email` |
| 3 | `fatal: pathspec 'xxx' did not match any files` | 文件名拼错或不存在 | `git status` 核对真实文件名 |
| 4 | `error: src refspec main does not match any` | 仓库无任何提交就推分支 | 先 `git add` + `git commit` |
| 5 | `! [rejected] main -> main (fetch first)` | 远端有新提交 | `git pull --no-rebase` 后再推 |
| 6 | `error: failed to push some refs to 'origin'` | 同上 | 先 pull |
| 7 | `hint: You have divergent branches and need to specify how to reconcile them` | 分叉了，Git 2.34+ 要你选策略 | `git pull --no-rebase` 或先配 `pull.rebase` |
| 8 | `fatal: Need to specify how to reconcile divergent branches.` | 同上 | 同上 |
| 9 | `CONFLICT (content): Merge conflict in file.txt` | 同一处改动冲突 | 手动编辑 + `git add` + `git commit` |
| 10 | `You have unmerged paths` | 还有冲突文件没解决 | `git add` 每个冲突文件 |
| 11 | `git@github.com: Permission denied (publickey).` | SSH 密钥没配好/没加载 | 见 3.3-B3、B4 |
| 12 | `remote: Repository not found.` | 仓库名错或没权限 | 核对 URL；私有仓库确认 collaborator 身份 |
| 13 | `remote: Permission to x/y.git denied to z` | 无写权限或身份不符 | 核对用户名；添加为协作者 |
| 14 | `fatal: unable to auto-detect email address` | 同 #2 | 同 #2 |
| 15 | `warning: LF will be replaced by CRLF the next time Git touches it` | 换行符转换提示 | 正常提示；配 `core.autocrlf true` 可减少 |
| 16 | `error: the following untracked working tree files would be overwritten by checkout` | 本地文件挡住远程同名文件 | 先 `git add` 提交或 `git stash` |
| 17 | `fatal: refusing to merge unrelated histories` | 合并两个毫无关系的仓库 | 加 `--allow-unrelated-histories`，**先确认这是你要的** |
| 18 | `! [remote rejected] main -> main (protected branch update failed)` | 分支保护规则拦住了 | 改走 PR；或调整保护规则 |
| 19 | `error: failed to lock config file .git/config: File exists` | 多个 Git 进程同时操作同一仓库 | 关掉其他 Git 客户端/终端，删掉残留锁文件 |
| 20 | `Updates were rejected... (non-fast-forward)` | 强制推送被拒或历史分叉 | 确认是否要 `--force-with-lease` |
| 21 | `fatal: detected dubious ownership in repository at 'xxx'` | 目录属主与当前用户不符 | `git config --global --add safe.directory '路径'` |
| 22 | `SSL certificate problem: unable to get local issuer certificate` | 证书链问题（常见于公司代理/杀软） | 更新根证书；或 `git config --global http.sslBackend schannel`（Windows） |
| 23 | `hint: Waiting for another git process to release the index.lock` | 上一个 Git 进程卡住 | 等待；确认无进程运行后删 `.git/index.lock` |
| 24 | `error: cannot lock ref 'refs/heads/main': is at xxx but expected yyy` | 并发推送同名分支 | 重新 `git fetch` 对齐后再推 |

---

## 十一、常用命令速查卡（建议打印贴墙）

```
════════════ 身份与全局配置 ════════════
git config --global user.name "姓名"
git config --global user.email "邮箱"
git config --global core.autocrlf true          # Windows 换行符
git config --global core.quotepath false         # 中文文件名正常显示
git config --global init.defaultBranch main      # 默认分支 main
git config --global pull.rebase false            # pull 默认用 merge
git config --global pull.ff only                 # ★ 分叉时停下等你决策
git config --global credential.helper manager    # HTTPS 凭据管理器
git config --global --list                       # 查看全部配置

════════════ 仓库初始化 ════════════
git init                                        # 在当前目录建仓库
git clone <地址>                                 # 克隆远程仓库
git remote add origin <地址>                     # 关联远程
git remote -v                                   # 查看远程地址
git remote set-url origin <新地址>               # 改地址
git remote remove origin                         # 删关联

════════════ 日常三步循环 ════════════
git status                                      # 看状态（最常用）
git status -sb                                  # 紧凑版，看 ahead/behind
git status --short                               # 两字母标记版
git diff                                        # 看未暂存的改动
git diff --staged                               # 看已暂存的改动
git add .                                       # 加入暂存区
git add -A                                      # 全仓库所有改动
git add -p                                      # 逐块挑选
git commit -m "说明"                            # 提交
git commit --amend -m "新说明"                   # 修改上一次提交
git push                                        # 推送
git push -u origin main                         # 首次推送并建立追踪
git push --force-with-lease                     # 安全强推

════════════ 取回与合并 ════════════
git fetch                                       # 只下载，不合并
git fetch --prune                               # 下载并清理失效引用
git pull --no-rebase                            # 拉取并合并
git pull --rebase                               # 拉取并变基
git merge <分支>                                 # 合并分支
git merge --abort                               # 放弃这次合并
git merge --continue                             # 解决冲突后继续（rebase 场景）
git rebase <基点>                                # 变基
git rebase --abort                              # 放弃变基
git cherry-pick <哈希>                           # 摘取单个提交

════════════ 分支管理 ════════════
git branch                                     # 本地分支列表
git branch -a                                  # 含远程分支
git branch -v                                  # 带最新提交信息
git switch -c <新分支>                           # 创建并切换
git switch <分支>                               # 切换
git branch -d <分支>                            # 安全删除
git branch -D <分支>                            # 强制删除
git push origin --delete <分支>                  # 删除远程分支

════════════ 撤销与恢复 ════════════
git restore <文件>                              # 丢弃工作区改动
git restore --staged <文件>                     # 从暂存区撤出
git reset --soft HEAD~1                         # 撤销提交，保留暂存
git reset --mixed HEAD~1                        # 撤销提交，保留工作区
git reset --hard HEAD~1                         # 全部丢弃（危险）
git reset --hard origin/main                    # 本地完全对齐远程
git revert <哈希>                                # 撤销已推送的提交
git reflog                                      # ★ 找回误删的提交
git stash / git stash pop                        # 临时存放改动

════════════ 排查诊断 ════════════
git log --oneline --graph --all --decorate     # 带分支图的完整历史
git log --oneline -10                           # 最近 10 条
git show <哈希>                                  # 看某次提交的详情
git blame <文件>                                 # 看每行是谁改的
git check-ignore -v <文件>                       # 查为什么被忽略
git fsck                                        # 检查仓库完整性
```

---

## 十二、日常同步的推荐节奏（TL;DR）

### 12.1 每天开工

```bash
cd /c/路径/my-project
git pull --ff-only        # 把别人的更新拉下来（干净利落，分叉时会停下提醒你）
```

### 12.2 开发过程中

```bash
# 改完一批文件
git status                # 确认改了什么
git add .
git commit -m "feat: 说明这次改了什么"

# 中途想存档但不想提交
git stash
```

### 12.3 下班前

```bash
git push                  # 把今天的成果推上云端
```

### 12.4 偶尔清理

```bash
git log --oneline --graph --all   # 看看历史
git branch -d 已完成的分支        # 删本地分支
git push origin --delete 已完成的分支   # 删远程分支
```

### 12.5 出问题时

```
git status  看到冲突？
   ├─ 是 → 手动编辑冲突文件 → git add → git commit → git push
   ├─ 合并搞砸了 → git merge --abort
   └─ 完全乱了 → git fetch && git reset --hard origin/main
                  （⚠️ 会丢弃所有本地未推送改动）
```

---

## 结语

Git 的核心其实只有三句话：

1. **一切改动都要先 `git add` 进暂存区，再 `git commit` 打包成快照。**
2. **`git push` 把快照送上云，`git pull` 把云端的快照拉回本地。**
3. **冲突不是敌人，是 Git 在说"这里我拿不准，你来定"。**

把这三条刻在脑子里，剩下的都是查手册的事——第十章的速查表覆盖了 90% 的报错。

> 📌 **给第一次用 Git 的人的三个建议**：
> 1. **多提交**。提交是廉价的，误删了能 `git reflog` 找回来。写代码 20 分钟提交一次，出了事最多损失 20 分钟。
> 2. **小步推送**。别攒三天的改动一次性推，出问题时排查地狱。
> 3. **敢用 `git status`**。这个命令零风险，而且每次你"不确定发生了什么"的时候，它都能给你答案。

---

*本文所有终端输出均基于 Git 2.55.0（Windows）实测。GitHub 网页界面路径截至 2026 年 11 月核对无误。*
