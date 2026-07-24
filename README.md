# Temporary Email Address

一个面向 Windows 的临时邮箱桌面客户端。项目使用 Python 标准库和 Tkinter 构建，将临时邮箱 API 封装为可直接操作的图形界面，无需手动处理请求、令牌或加密载荷。

## 功能

- 获取、搜索、随机选择和收藏可用域名
- 创建自定义前缀或随机前缀的临时邮箱
- 支持切换到 Emailnator，生成真实风格的临时 Gmail / GoogleMail 地址
- 手动或定时刷新收件箱并查看邮件正文
- 支持 HTTP、HTTPS 和 SOCKS5 代理（自建 API）
- 在本地保存收藏域名和自动刷新设置
- 后台执行网络请求，避免阻塞界面

## 运行要求

- Windows 10/11
- Python 3.9 或更高版本（包含 Tkinter）
- Windows 自带的 `curl.exe`，或 PATH 中可用的 `curl`
- 可访问的临时邮箱 API 服务

## 快速开始

双击 `启动临时邮箱.cmd`，脚本会自动查找可用的 Python 3 解释器。也可以从终端运行：

```powershell
py -3 mail_api_gui.py
```

如需切换 API 服务或认证信息，可在当前 PowerShell 会话中设置环境变量：

```powershell
$env:TEMP_MAIL_API_URL = "https://example.com"
$env:TEMP_MAIL_X_AUTH = "your-auth-value"
py -3 mail_api_gui.py
```

代理地址和自动刷新间隔可直接在应用界面配置。本地偏好会写入 `mail_api_settings.json`。

## Emailnator Gmail 模式

界面右上角可切换到 **Emailnator Gmail**。该模式不走自建 API，而是通过本机真实 Chrome
（GenericAgent 的 `TMWebDriver` / `tmwd_cdp_bridge`）调用 [emailnator.com](https://www.emailnator.com/)。

使用前请确认：

1. GenericAgent 的 TMWebDriver master 已运行（端口 `18765` / `18766`）
2. Chrome 已安装 `tmwd_cdp_bridge` 扩展，并至少打开一个普通网页
3. 浏览器中可正常打开并完成 `www.emailnator.com` 的 Cloudflare 验证

可选环境变量：

```powershell
$env:GENERICAGENT_ROOT = "D:\Test\GenericAgent"
$env:EMAILNATOR_URL = "https://www.emailnator.com/"
```

## 项目结构

- `mail_api_gui.py`：API 客户端、Tkinter 界面和程序入口
- `启动临时邮箱.cmd`：Windows 快速启动脚本
- `PRODUCT.md`：产品定位和界面设计原则
- `compressed_1783912129721.jpg`：项目图片资源
- `www.emailnator.com/`：Emailnator 页面离线快照（仅供参考）

## 开发与检查

项目不依赖第三方 Python 包。提交修改前至少运行语法检查：

```powershell
python -m compileall -q mail_api_gui.py
```

新增可测试逻辑时，请在 `tests/` 下添加 `unittest` 测试，并运行：

```powershell
python -m unittest discover -s tests -v
```

请勿提交真实认证信息、会话令牌或本地生成的设置文件。

## License

本项目采用 [MIT License](LICENSE)。
