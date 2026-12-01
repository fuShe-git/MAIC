# 用户登录与短信验证码配置

本文说明登录鉴权需要的最小配置，以及阿里云短信 AccessKey、签名、模板的获取方式。
所有密钥只写入 `server/.env`（不要提交到仓库），`.env.example` 只保留空值模板。

## 1. JWT 配置

| 变量 | 说明 |
| --- | --- |
| `JWT_SECRET` | token 签名密钥，建议 32 字节以上随机串，例如 `openssl rand -hex 32` |
| `JWT_EXPIRE_DAYS` | 登录态有效天数，默认 `7` |

未配置 `JWT_SECRET` 时服务仍可启动，但会使用进程级临时密钥：重启后所有登录态失效。

## 2. 阿里云短信认证配置（号码认证服务）

本项目使用「号码认证服务 → 短信认证」的 `SendSmsVerifyCode` 接口。个人实名账号可以直接使用系统赠送的签名和模板，无需企业资质，也无需走普通短信服务的签名审核。

### 2.1 开通服务与获取 AccessKey

1. 登录阿里云控制台，搜索「号码认证服务」并开通「短信认证」（控制台地址：`dypns.console.aliyun.com`）。
2. 右上角头像 → **AccessKey 管理** → **创建 AccessKey**。
3. 建议用 RAM 子账号并只授予短信认证相关权限，避免主账号密钥泄露。
4. 得到 `AccessKey ID` 与 `AccessKey Secret`，填入 `.env`。

### 2.2 获取系统赠送的签名和模板

1. 进入号码认证控制台的「短信认证」页面。
2. 在签名配置页选择系统赠送的签名名称（如 `恒创联众`），填入 `ALIYUN_SMS_SIGN_NAME`。赠送签名不支持自定义。
3. 在模板配置页选择系统赠送的验证码模板，拿到模板 CODE（形如 `100001`），填入 `ALIYUN_SMS_TEMPLATE_CODE`。赠送签名只能搭配赠送模板。
4. 赠送模板通常含 `${code}` 和 `${min}` 两个变量，本项目会同时赋值（验证码和有效期分钟数），变量名需与模板保持一致。
5. 若页面提示需要测试，把接收手机号加入测试白名单；正式使用需购买套餐包或按量计费。

> 注意：这里的签名和模板属于「短信认证」产品，不能用于普通短信服务（dysmsapi）的 `SendSms` 接口，否则会报 `isv.SMS_TEMPLATE_ILLEGAL`（账号下找不到对应模板）。

### 2.3 环境变量

```dotenv
SMS_PROVIDER=aliyun
ALIYUN_SMS_ACCESS_KEY_ID=your-access-key-id
ALIYUN_SMS_ACCESS_KEY_SECRET=your-access-key-secret
ALIYUN_SMS_SIGN_NAME=恒创联众
ALIYUN_SMS_TEMPLATE_CODE=100001
ALIYUN_SMS_REGION=cn-hangzhou
SMS_CODE_TTL_MINUTES=5
SMS_RESEND_INTERVAL_SECONDS=120
SMS_DAILY_LIMIT_PER_PHONE=3
SMS_MAX_VERIFY_ATTEMPTS=5
```

## 3. 本地调试（不发真实短信）

短信未配置或不想产生费用时，把 `SMS_DEBUG_CODE=true`（或 `DEBUG=true`）：

- 后端把验证码写入日志，并在 `/api/auth/sms/send` 响应里返回 `debugCode`；
- 前端登录/注册页会直接展示「开发模式验证码：xxxxxx」；
- **生产环境必须设置为 `false`**，否则任何人都能拿到验证码。

## 4. 接口一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/auth/sms/send` | 发送验证码，`scene` 为 `register` 或 `login` |
| POST | `/api/auth/register` | 手机号 + 验证码 + 密码注册，成功直接返回 token |
| POST | `/api/auth/login/password` | 手机号 + 密码登录 |
| POST | `/api/auth/login/sms` | 手机号 + 验证码登录 |
| GET | `/api/auth/me` | 校验 token 并返回当前用户 |
| POST | `/api/auth/logout` | 退出登录（JWT 无状态，前端清除本地 token） |

除健康检查、登录注册、课件 HTML/音视频资源外，其余业务接口都要求
`Authorization: Bearer <token>`。

课件 HTML、封面、音视频使用 `<iframe>` / `<img>` / `<video>` 加载，无法携带
`Authorization` 头，因此登录成功后会额外写入一个 HttpOnly 资源 Cookie
（`maic_asset_token`），资源接口用该 Cookie 确定当前手机号并只访问该用户的产物目录。
生产环境走 HTTPS 时请设置 `ASSET_COOKIE_SECURE=true`。

## 5. 数据隔离规则

- 所有业务数据（课件、备注、文件夹、大模型配置、向量化配置、生成文件、聊天会话）
  都按登录手机号隔离；
- 后端只信任 JWT 对应的用户记录，不接受前端传入手机号；
- 系统内置 / `.env` 默认模型对所有用户可用，但用户自己新增或修改的配置
  （包括 API Key、模型列表）仅本人可见、本人可用；
- 升级前已有的数据统一归到手机号 `17837339775`。

## 6. 兜底与限制

- 同手机号 60 秒内只能发送一次，24 小时有发送上限；
- 验证码 5 分钟有效、一次一用，输错 5 次作废；
- 密码要求 8-64 位且同时包含字母和数字，数据库只存 bcrypt 哈希；
- token 过期或账号被禁用时统一返回 `401`，前端自动清除登录态并跳转登录页。
