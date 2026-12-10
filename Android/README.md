# Android（MaaFwApp）接入说明

把本仓库的资源打成 APK 的完整操作清单。壳工程是 [`Aliothmoon/MaaFwApp`](https://github.com/Aliothmoon/MaaFwApp)，
以 Git 子模块固定在 `Android/MaaFwApp`，**不要改它的源码**；升级只需更新子模块提交。

```
Android/
├── MaaFwApp/          # 上游壳工程（子模块）
├── profile.yaml       # 打包配方：装哪些资源、应用包名、agent 怎么拉起
├── build-local.ps1    # 本机一键出包脚本（-Target phone|emulator|universal）
├── build-local.cmd    # 上者的 .cmd 包装，内部带 -ExecutionPolicy Bypass
├── dist/              # 本地打包成品归档（gitignore），真机/模拟器包可共存
├── 本地打包指南.md     # 本机出包的分架构操作手册（真机 / 模拟器两种后缀）
└── agent-dist/        # 构建产物（gitignore），agent 运行时
```

> 只想在本机打一个自测 APK：直接看 [本地打包指南](本地打包指南.md)。
> 本文讲的是接入原理、配方字段与 CI 发布流程。

## 一、前置环境

| 依赖 | 要求 | 说明 |
| --- | --- | --- |
| JDK | 17+（CI 用 21） | `compileSdk 37 / targetSdk 36 / minSdk 28`，Java target 17 |
| Android SDK | platform **37.x**（37.0 / 37.1 / 37.2，由 AGP 按 `compileSdk 37` 选） | 由 AGP 自动下载；手工预装用 `sdkmanager --install "platforms;android-37.0"`（不存在裸 `android-37`） |
| NDK | 建议 `29.0.13113456` | `app` 模块有 `externalNativeBuild`，缺 NDK 直接出包失败 |
| CMake | **3.22.1** | `app/build.gradle.kts` 里写死了 `version = "3.22.1"` |
| Python | 3.13 | 只用于两个打包脚本，纯标准库，无需装依赖 |

```bash
sdkmanager --install "cmake;3.22.1" "ndk;29.0.13113456"
```

> 平台包不用手工点名：Android 16 起按次要版本细分（`platforms;android-37.0 / 37.1 / 37.2`），
> 仓库里**没有**裸的 `android-37`；具体要哪一版由 AGP 按 `compileSdk` 自动下载（许可已接受时生效），
> 想省一次下载可以预装 `platforms;android-37.0`。

## 二、拉取子模块

```bash
git submodule update --init --recursive
```

发版前先同步上游壳工程（否则 APK 的 versionCode 不变，覆盖安装 / 应用内更新会失效）：

```bash
git submodule update --remote Android/MaaFwApp
git add Android/MaaFwApp && git commit -m "chore: bump MaaFwApp"
```

## 三、依赖清单怎么分工

| 文件 | 作用 |
| --- | --- |
| `requirements.txt` | **唯一公共源**（桌面运行 + 桌面打包 + Android 叠加的基底） |
| `requirementsAndroid.txt` | **只放覆盖项**（与桌面不同版本、或 Android 需要特换的包），默认只有注释 |

Android 侧构建时这样调用：

```bash
python scripts/build_agent_bundle.py \
  --out ../../Android/agent-dist \
  --requirements ../../requirements.txt \
  --requirements ../../requirementsAndroid.txt \
  --exclude opencv-python-headless \
  --exclude scikit-image \
  --exclude pillow \
  --require pillow==11.0.0 \
  --extra-index-url https://chaquo.com/pypi-13.1/
```

为什么必须这样拆（`build_agent_bundle.py` 的真实行为）：

- `maafw` / `numpy` / `StrEnum` 由内核 `MaaAgentCoreAndroid` 自带，脚本会丢弃工程里的 pin（只打一行 `core ships X` 日志）；
- `MaaAgentBinary` 命中 `DEVICE_DROP`（设备上走 `MAAFW_BINARY_PATH`），同样被丢弃；
- 环境 marker 是按**构建机**求值的，`xxx ; sys_platform != "android"` 在 CI 上恒真，**不管用**；
- 不支持嵌套 `-r`，所以不能用「common + 端特有」的分层写法；
- `opencv-python-headless` / `scikit-image` 没有 Android 轮子（后者还会拖 `scipy`），只能靠 `--exclude` 剔除；
- **Pillow 只在 Chaquopy 自己的 `pypi-13.1` 索引上有轮子**（默认的 `pypi-upstream` 里没有，会报 `No matching distribution found for pillow`），最高版本 `11.0.0`（`cp313` + `android_24`，minSdk 28 可用）。所以用 `--exclude pillow` 丢掉桌面的裸 `pillow`，再用 `--require pillow==11.0.0` 固定装回来——这样桌面即使把 Pillow 锁成别的版本也不会在手机上撞冲突。

> 代价：`agent/custom/action/tayin.py` 依赖 cv2/skimage，**手机上「拓印」任务不可用**，
> 其余功能不受影响（`agent/custom/action/__init__.py` 里已做条件导入降级）。

## 四、打 agent 运行时（`Android/agent-dist`）

```bash
cd Android/MaaFwApp

# 内核 tag 必须与 requirements.txt 的 MaaFw 同版本，脚本默认值是 5.13.0，别偷懒不开参数
pin=$(grep -iE '^MaaFw\s*==' ../../requirements.txt | sed -E 's/.*==\s*//')

# debug：只打 arm64，包体小一半
python scripts/build_agent_bundle.py --out ../agent-dist --abi arm64-v8a \
  --core-tag "3.13.15-maafw${pin}" \
  --requirements ../../requirements.txt --requirements ../../requirementsAndroid.txt \
  --exclude opencv-python-headless --exclude scikit-image \
  --exclude pillow --require pillow==11.0.0 \
  --extra-index-url https://chaquo.com/pypi-13.1/

# release：双 ABI（与 release 的 abiFilters 对齐）
python scripts/build_agent_bundle.py --out ../agent-dist --abi arm64-v8a --abi x86_64 \
  --core-tag "3.13.15-maafw${pin}" \
  --requirements ../../requirements.txt --requirements ../../requirementsAndroid.txt \
  --exclude opencv-python-headless --exclude scikit-image \
  --exclude pillow --require pillow==11.0.0 \
  --extra-index-url https://chaquo.com/pypi-13.1/
```

PowerShell 等价写法（Windows）：

```powershell
cd d:\codeWork\Maa_MHXY_MG\Android\MaaFwApp
$pin = (Select-String -Path ..\..\requirements.txt -Pattern '^\s*MaaFw\s*==').Line -replace '.*==\s*','' -replace '\s',''
python scripts\build_agent_bundle.py --out ..\agent-dist --abi arm64-v8a `
  --core-tag "3.13.15-maafw$pin" `
  --requirements ..\..\requirements.txt --requirements ..\..\requirementsAndroid.txt `
  --exclude opencv-python-headless --exclude scikit-image `
  --exclude pillow --require pillow==11.0.0 --extra-index-url https://chaquo.com/pypi-13.1/
```

> 日志里出现 `drop MaaFw==x.y.z  core ships <另一个版本>（project pins …, core wins）` 就说明
> `--core-tag` 传错了——这样一个 5.13.0 的 Python 绑定配上 5.16.1 的 `.so`，装机后会连不上。

产物结构（就是配方里 `agent.sourceDir` 指向的目录）：

```
Android/agent-dist/
└── arm64-v8a/
    ├── bundle/bin/python3, prefix/, site-packages/
    └── jniLibs/            # 只有编译型 agent 才会用到
```

内核版本由 `--core-tag` 决定，默认 `3.13.15-maafw5.13.0`，**必须与铺进 APK 的 MaaFramework
`.so` 同版本**。

### MaaFw 版本只有一个真源：`requirements.txt`

桌面与手机共用同一份版本控制——`requirements.txt` 里的 `MaaFw==x.y.z`。CI 直接从该行推导
两个必须成对的 tag，并校验两边 release 都存在后才继续：

| 由 `MaaFw==x.y.z` 推导 | 值 | 用途 |
| --- | --- | --- |
| MaaFramework tag | `v<x.y.z>` | `setup_maa_framework.py --tag` → APK 的 `.so` |
| MaaAgentCoreAndroid tag | `3.13.15-maafw<x.y.z>` | `build_agent_bundle.py --core-tag` → CPython + `maa` 包 |

改版本 = 只改 `requirements.txt` 一行。若某个版本还没出 Android 内核，CI 会在解析步骤直接失败并
提示 `MaaAgentCoreAndroid 没有 3.13.15-maafw<x.y.z>`（此时手机端只能停在旧版本，桌面可独立升级）。

本地手动打 dist 时按需传：

```bash
pin=$(grep -iE '^MaaFw\s*==' requirements.txt | sed -E 's/.*==\s*//')
python scripts/build_agent_bundle.py --out ../agent-dist --abi arm64-v8a \
  --core-tag "3.13.15-maafw${pin}" ...
```

## 五、铺 MaaFramework 原生库

```bash
cd Android/MaaFwApp
pin=$(grep -iE '^MaaFw\s*==' ../../requirements.txt | sed -E 's/.*==\s*//')
python scripts/setup_maa_framework.py --tag "v${pin}" --abi arm64-v8a   # release 用 --abi all
```

`.so` 落在 `app/src/main/jniLibs/<abi>/`，同时写 `.maafwversion`（界面「关于」里显示）。
这一步**不要缓存产物**，否则手动 `--tag` 会被旧的 zip 覆盖。

> ⚠️ 千万别省略 `--tag`：脚本默认取 GitHub 上**最新** release（当前已是 `v6.0.0`），
> 那样会和 agent 绑定的 5.16.x / 5.13.x 直接错配。tag 只能来自 `requirements.txt` 的 `MaaFw`。

## 六、写 `local.properties`

```properties
# Android/MaaFwApp/local.properties
sdk.dir=D:/Android/Sdk
pi.profile=D:/codeWork/Maa_MHXY_MG/Android/profile.yaml
build.debugAbi=arm64-v8a
```

- `pi.profile` 也可以改用环境变量 `PI_PROFILE`（CI 就这么做）；
- 配方里的相对路径相对 `profile.yaml` 自身所在目录，`assets: ..` 就是仓库根；
- `build.debugAbi` / `build.releaseAbi` 只从 `local.properties` 读，逗号分隔；**不写**就是双 ABI；
- 裁剪 ABI 时，`setup_maa_framework.py` 的 `--abi`、`build_agent_bundle.py` 的 `--abi`、
  这里的 `build.*Abi` 三处必须一致，否则 APK 会宣称支持一个没带运行时的架构。

## 七、出包

```bash
cd Android/MaaFwApp
./gradlew :app:assembleDebug     # Windows: .\gradlew.bat
./gradlew :app:assembleRelease
```

只想同步资源（改完配方或任务后）：

```bash
./gradlew :app:syncPiAssets :app:verifyPiAssets
./gradlew :app:syncAgentAssets :app:syncAgentJniLibs
```

产物在 `app/build/outputs/apk/{debug,release}/`。

## 八、签名

环境变量优先于 `local.properties`：`KEYSTORE_PATH` / `KEYSTORE_PASSWORD` / `KEY_ALIAS` / `KEY_PASSWORD`。
缺失时**不报错，只是出未签名包**（本地验证够用，不能发布）。

签名材料是一份 `.jks`（Java KeyStore，存私钥 + 自签证书），CI 里没有这个文件，所以拆成四个 secret 传入：

| Secret | 是什么 | 从哪来 |
| --- | --- | --- |
| `KEYSTORE_BASE64` | 整个 `.jks` 文件的 base64 文本；CI 解码回 `release.jks`，再把 `KEYSTORE_PATH` 指过去 | Linux/macOS：`base64 -w0 release.jks`；Windows：`[Convert]::ToBase64String([IO.File]::ReadAllBytes('D:\path\release.jks'))`（单行，**不要用 `certutil`**，它会插行头行尾标记与换行） |
| `KEYSTORE_PASSWORD` | keystore 文件本身的保护密码 | 生成 keystore 时设的 storepass |
| `KEY_ALIAS` | keystore 里那条私钥的别名 | `keytool -list -v -keystore release.jks` 可查（输出里的「别名」/`Alias name`） |
| `KEY_PASSWORD` | 该别名对应私钥的密码（常与 storepass 相同） | 生成时的 keypass |

为什么必须签名（未签名 APK 的后果）：

- Android 不允许安装未签名 APK（`INSTALL_PARSE_FAILED_NO_CERTIFICATES`），模拟器/手机会直接拒绝；
- 同一应用的所有版本**必须用同一签名**，换签名就等于换应用：用户必须先卸载，数据全丢；
- 应用内更新（Mirror 酱 / APK 自身的更新检查）会核对签名，不一致时拒绝覆盖安装。

没有 keystore 时先生成一份（**备份并长期保存，丢了就无法给已装机用户发更新**）：

```bash
keytool -genkeypair -v -keystore release.jks -alias maa_mhxy \
  -keyalg RSA -keysize 2048 -validity 36500 \
  -storepass <keystore密码> -keypass <私钥密码> \
  -dname "CN=Maa_MHXY_MG, OU=dev, O=dev, L=CN, ST=CN, C=CN"
```

CI 里对应四个 secrets：`KEYSTORE_BASE64`、`KEYSTORE_PASSWORD`、`KEY_ALIAS`、`KEY_PASSWORD`，
以及已有的 `MirrorChyanUploadToken`。**`.jks` 与密码不要提交进仓库**（`.gitignore` 已忽略 `*.jks` / `*.keystore`）。

## 九、CI 行为与出包开关

| 触发 | 行为 | 产物 |
| --- | --- | --- |
| push 到 `main`/`master`（改动 `Android/**`、`agent/**`、`resource/**`、`tasks/**`、`interface.json`、`requirements*.txt` 等） | debug 构建；仓库变量 `ANDROID_PUSH_ASSEMBLE=release` 时为签名 release 构建 | artifact `android-debug-apk` / `android-release-apk`；再设 `ANDROID_PUBLISH_RELEASE=true` 时发成 GitHub Release `v<版本号>+<分支>` |
| pull request | 同上，默认 debug 构建 | artifact（不发布） |
| 打 `v*` 标签 | 签名 release 构建（**仅 arm64-v8a**） | `Maa_MHXY_MG-android-arm64-v8a-<tag>.apk`，附到同名 Release |
| 手动 `workflow_dispatch` | 自选 `debug` / `release`，可临时指定 `maafw_tag` | 同上 |

> 标签发布时 Release 由 `install.yml` 在所有桌面产物就绪后才创建，而 Android 构建是并行跑的。
> 所以 APK 上传那一步会**轮询等待 Release 出现（最多 30 分钟）**，等不到就先建一个占位 Release 再挂包；
> 反过来，`mirrorchyan_release` 的 Android 上传 job 会**轮询等待 APK 挂上 Release（最多 10 分钟）**，
> 始终没有才跳过并打 warning（不再失败、也不会自动开 issue）。
>
> 注意时序：`install.yml` 一建好 Release 就会 dispatch `mirrorchyan_release`，而 APK 往往晚几十秒才挂上，
> 所以「一次性检查」必定落空——这也是早期版本 Android 一直没上架 Mirror 酱的原因。

**临时不发 Android 版**：仓库 → Settings → Secrets and variables → Actions → **Variables** →
新建 `ENABLE_ANDROID`，值填 `false`。此时 `android.yml` 的 job 与 Mirror 酱的 Android 上传 job
都会跳过；删掉该变量或改成 `true` 即恢复。

**自己的 fork 出 release 包**：fork 不会继承上游的 secrets 和仓库变量。想在自己的仓库里出能覆盖安装的包，
先按第八节生成一份 keystore、配好四个签名 secrets，再新建仓库变量 `ANDROID_PUSH_ASSEMBLE`，值填 `release`。
之后推送到 `main` 出的就是签名 release 包（artifact `android-release-apk`），签名固定，新包可以直接覆盖安装；
删掉该变量即恢复为 debug。另外 fork 的默认令牌权限是只读，调用方不显式声明 `permissions` 时
`android.yml` 会在启动阶段判无效，所以 `android.yml` 里声明了 `contents: write`。

想让应用内「检查更新」直接从自己的仓库升级，再加两个仓库变量（都在 `android-build.yml` 里生效）：

| 变量 | 值 | 作用 |
| --- | --- | --- |
| `ANDROID_PUBLISH_RELEASE` | `true` | 推送 / 手动触发的签名 release 包发成本仓库的 GitHub Release，tag 为 `v<版本号>+<分支>`（版本号含 `-` 时标成预发布） |
| `ANDROID_UPDATE_REPOSITORY` | `owner/repo` | 打包前把进包的那份 `interface.json` 改成查该仓库，并去掉 `mirrorchyan_rid` |

去掉 `mirrorchyan_rid` 是必须的：只要它还在，GitHub 源会先问 Mirror酱 要上游的版本号，fork 自己的 Release
永远选不中（见第十节）。这样出的版本号形如 `4.0.2-alpha.3`，属于预发布，应用里的更新渠道要选**公测版**才看得到。

tag 没有直接打在分支上，而是挂在一条没有父提交的旁支提交上（源码树与构建的提交相同）：
`git describe` 若把它当成最近的 tag，之后的版本号会变成 `x.y.z-alpha.N.M`，越叠越长。

## 十、应用内更新与 Mirror 酱

桌面包和 APK **共用同一个 Mirror 酱项目**（`interface.json` 的 `mirrorchyan_rid: Maa_MHXY_MG`），
配方里不写 `update.mirrorchyanRid`，直接沿用该 rid；两者靠 `os` / `arch` 区分资产。

| 包 | rid | 上传 job |
| --- | --- | --- |
| 桌面（win/macos/linux × arch） | `Maa_MHXY_MG` | `mirrorchyan_release.yml` 的矩阵 job |
| Android APK | `Maa_MHXY_MG`（同一 rid） | 同文件的 `mirrorchyan_release_android` job |

`filename` 分别限定为 `Maa_MHXY_MG-<os>-<arch>-*` 与 `Maa_MHXY_MG-android-arm64-v8a-*`，互不干扰。

更新源的 GitHub 一路不经过 Mirror酱 上传：应用直接读 GitHub Releases 列表，把 tag 名当版本号做 SemVer 比较
（`+` 后面的构建信息不参与），再按文件名里的 ABI 标记挑 APK。它查哪个仓库取决于进包的 `interface.json` 的
`github` 字段；fork 自己发 Release 的做法见第九节的 `ANDROID_UPDATE_REPOSITORY`。

**CI 只构建 arm64-v8a**（真机），所以 Release 资产与 Mirror 酱上架的 Android 包都只有这一个架构。
需要 x86 模拟器包或双 ABI 通用包时，用本地脚本 `build-local.ps1 -Target emulator|universal` 自行打，
它们不会上传到 Release / Mirror 酱。

**os / arch 必须与 APK 内的查询参数一致**（见 `MaaFwApp/app/.../update/MirrorChyanUpdate.kt` 与 `AndroidAbi`）：

| 上传 job 里的值 | 应用端查询 | 说明 |
| --- | --- | --- |
| `os: android` | `os=android`（固定） | 不能写 win/mac/linux，否则应用永远查不到 |
| `arch: arm64` | 单架构 arm64 包会带 `arch=arm64`（`AndroidAbi.ARM64.mirrorArch`） | 若是 universal 包则应用端**不带** arch，那时这里必须留空 |

通道按版本名自动判定：含 `beta` → beta，含 `rc` → beta，含 `alpha` → alpha，其余 → stable。
所以 `v3.1.7-beta.6` 只出现在 **beta** 通道，查 stable 看不到它属于正常。

> ⚠️ **GitHub 的 "latest release" 会排除 prerelease**：`gh release view`（不带 tag）拿到的是
> 最近的正式版（例如 v3.1.6），而 `v3.1.7-beta.x` 属于 prerelease。所以工作流里找「最新 Release」
> 一律用 `gh release list --jq '[.[]|select(.isDraft==false)][0].tagName'`，并把该 tag 显式传给
> `MirrorChyan/uploading-action` 的 `tag` 输入——否则会一直盯着旧版本、永远等不到新 APK。

自查命令（把 `beta` 换成实际的通道）：

```bash
curl "https://mirrorchyan.com/api/resources/Maa_MHXY_MG/latest?os=android&channel=beta&current_version=0.0.0"
# 有 android 记录 -> code: 0 并返回 version_name；没有 -> HTTP 404
```

将来若确实要给 APK 单独一条流，再在 `profile.yaml` 里加 `update.mirrorchyanRid` 覆写。

## 十一、装机与运行

1. 安装 APK（Android 9 / API 28 及以上）；
2. 授予通知权限、加入电池白名单（前台服务保活要用）；
3. 选 Shizuku 或 root，授权并等服务连上（没连上只能看界面，跑不了任务）；
4. 首次启动会解包资源；选服务器、核对任务、开始。

本项目已具备后台模式所需的 `StartApp` 任务（`tasks/start_android.json` → `resource/base/pipeline/start_android.json`，
目标包名 `com.netease.my`）。因为资源按 16:9 制作，配方关掉了前台模式（手机多为 20:9，会被比例检查打断任务）。

### 应用分身

系统「应用分身」里的游戏装在另一个 Android 用户下（ColorOS 为 999）。壳的 `StartApp` / `StopApp` 以当前用户身份启动，
拉不起分身，所以 `启动游戏`、`启动app`、`停止游戏` 各有一个身份选项（`启动身份` / `启动app身份` / `停止身份`）。
选「应用分身」后改由 agent 跨用户启停（`agent/custom/action/app_user.py`，执行 `am` / `pm`，仅手机版可用）：

- **分身用户ID**：留空自动识别装了这个游戏的分身。设备上有多个分身都装了游戏时（联想 ZUI 平板最多 1+4 个分身）
  会报错，需要在选项里手填用户 ID。
- **分身包名**：分身所在的包名，官服和混服是 `com.netease.my`。它与 `启动包名` / `停止包名` 相互独立，
  分身不是官服包时在这里改。
- 已经在虚拟屏上的分身只切到前台，不会被重启；在主屏上运行或没在运行的分身会先结束再启动。
- 壳的看门狗和「任务自动结束时关闭目标应用」仍只按包名识别应用。本体和分身同时运行时可能误操作本体，请只跑分身。

## 十二、常见错误对照

| 现象 | 原因 / 处理 |
| --- | --- |
| 一点开始就提示 native 加载失败 | 没跑 `setup_maa_framework.py`，或 jniLibs 的 ABI 与 `build.*Abi` 不一致 |
| 构建报 `agent.sourceDir is set but agent.runtimes is empty` | 配方的 `agent.sourceDir` 与 `agent.runtimes` 必须成对 |
| 构建报 `the agent runtimes in the profile do not match ...` | `agent-dist` 没打全（ABI 少一份），或 `agent.abi` 写多了；`runtimes[n]` 从 0 数 |
| 构建报 `unsupported requirements option line` | 依赖清单里出现 `-r` / `--hash` 等选项行，脚本不支持嵌套 |
| pip 阶段失败 `no Android wheel` | 该包没有 Android 轮子：改 pin、加 `--extra-index-url`，或加 `--exclude` |
| `No matching distribution found for pillow` | Pillow 只有 Chaquopy `pypi-13.1` 索引有轮子（默认索引里没有）：加 `--exclude pillow --require pillow==11.0.0 --extra-index-url https://chaquo.com/pypi-13.1/` |
| 任务提示「Agent 启动失败」 | 看 `adb logcat -s MaaFw` 里 `MaaRunner: prepare failed: agent[n]:` 那行；设置里开调试模式可把 logcat 打进日志包 |
| 换了资源重装还是旧内容 | versionCode 没变（子模块没更新 / 主仓没提交），清应用数据或重新提交；必要时 `git submodule update --remote` |
| 虚拟屏里画面为空 | 任务里没有 `StartApp`，或前台模式抢占了目标应用 |
| 「拓印」任务失败 | 手机上没有 cv2 / scikit-image，属预期降级 |
| 选了「应用分身」后任务一开始就失败 | 看 agent 日志：提示没有找到分身就先在系统设置里给游戏开启分身；提示有多个分身就在选项里手填分身用户ID |
| 打包体积过大 | 检查 `profile.yaml` 的 `include` 白名单，`MaaCommonAssets`（约 430MB）、`docs`、`debug` 都必须在包外 |

排查命令：

```bash
adb logcat -s MaaFw
```

## 十三、数据与升级

- App 更新只整体替换包内根级条目（`interface.json`、`tasks/`、`resource/`、`agent/` 等）；
- 因此运行期数据**不要写进 `agent/`**：`agent/utils/utils.py` 的 `LocalStorage` 在 Android 上
  已改写到 `<PI 根>/debug/storage/`（`debug/` 不在包里，跨更新保留）；
- agent 自己的日志按 MaaFramework 习惯写 `<PI 根>/debug/`，导出日志时会被一并打包（见配方 `logs.include`）。
