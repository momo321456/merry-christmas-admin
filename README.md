# 圣诞树后台 · Christmas Admin

配套 [`merry-christmas`](https://momo321456.github.io/merry-christmas/) 的轻量内容管理后台。  
零第三方依赖，只需 Python 3；可以管理文案、照片墙、24 天倒数、访客愿望和专属链接。

![后台预览](docs/admin-dashboard.png)

![后台登录](docs/admin-login.png)

## 能管理什么

- **站点文案**：主标题、副标题、默认收件人/署名、信件正文、开场提示、礼物说明
- **照片墙**：上传、压缩、标题/说明、显示/隐藏、排序、删除
- **24 天倒数**：每天一条文案，并可指定当天使用的照片
- **愿望瓶**：接收访客在树下礼物里提交的愿望，标记已读/未读、删除
- **专属链接**：按收件人、署名、信件内容生成带参数的链接
- **即时生效**：保存后前台刷新即可看到，无需重新构建

## 快速启动

需要 Python 3.6+，不需要安装任何 pip 依赖。已在 Alibaba Cloud Linux 3 的 Python 3.6 上验证兼容。

```bash
cd merry-christmas-admin
ADMIN_PASSWORD='换成一个足够长的密码' PORT=3000 python3 server.py
```

打开：

- 前台：`http://服务器IP:3000/`
- 后台：`http://服务器IP:3000/admin`

如果没有设置 `ADMIN_PASSWORD`，启动时会生成一个临时密码并打印到终端；**正式环境务必用环境变量固定密码**。

## 部署文件

```text
server.py                  # 零依赖 HTTP 服务、API、登录、数据维护
public/index.html          # 前台页面（服务端注入后台数据）
admin/index.html           # 后台单页
data/state.json            # 运行时生成：文案、照片元数据、日历、愿望
data/uploads/              # 运行时生成：上传的照片
deploy/xmas-admin.service  # systemd 示例
deploy/nginx.conf.example  # Nginx + HTTPS 示例
Dockerfile
docker-compose.yml
.env.example
```

## 生产部署（阿里云 Linux）

### 1. 安装

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin xmas || true
sudo mkdir -p /opt/merry-christmas-admin
sudo cp -r ./* /opt/merry-christmas-admin/
sudo mkdir -p /opt/merry-christmas-admin/data/uploads
sudo chown -R xmas:xmas /opt/merry-christmas-admin
```

### 2. 密码环境文件

```bash
sudo install -m 600 -o root -g root /dev/null /etc/xmas-admin.env
printf 'ADMIN_PASSWORD=%s\nHOST=127.0.0.1\nPORT=3000\n' "$(openssl rand -base64 24)" | sudo tee /etc/xmas-admin.env
```

把生成出来的密码保存好；之后在后台登录使用。`HOST=127.0.0.1` 表示只允许本机/反向代理访问，不要直接暴露 3000 端口。

### 3. systemd

```bash
sudo cp deploy/xmas-admin.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now xmas-admin
sudo systemctl status xmas-admin
```

### 4. Nginx 反向代理

把 `deploy/nginx.conf.example` 里的域名、证书路径改好后放到 Nginx 配置目录：

```bash
sudo nginx -t && sudo systemctl reload nginx
```

对外只暴露 `80/443`，不要让 `3000` 端口直接暴露到公网；后台建议通过 HTTPS 访问，必要时再加一层 Nginx IP 白名单或只允许 SSH 隧道访问。

### 临时访问后台（还没有域名/HTTPS）

在本地电脑开 SSH 隧道，不把后台端口开放到公网：

```bash
ssh -L 3000:127.0.0.1:3000 root@你的服务器IP
```

然后在本地浏览器打开 `http://127.0.0.1:3000/admin`。  
如果服务监听在 `127.0.0.1`，这是最安全、最简单的临时方案。正式给微信用户打开前台，仍然建议绑定域名并配置 HTTPS。

### 5. 用 Docker（可选）

```bash
cp .env.example .env
# 编辑 .env 里的 ADMIN_PASSWORD
docker compose up -d --build
```

数据通过 `./data` 挂载持久化。

## 数据与备份

所有内容都在：

```text
data/state.json
data/uploads/
```

直接复制这两个路径即可备份。恢复时覆盖后重启服务。

## 前台专属链接

后台里的“专属链接”会生成：

```text
https://你的域名/?to=小美&from=阿哲&msg=今晚一起看雪。
```

还支持：

- `?intro=1`：强制重播开场雪字
- `?unlock=all`：预览全部 24 天倒数

链接参数会覆盖后台的默认收件人、署名和信件内容。

## 安全说明

- 后台只有一个管理员密码；建议 20 位以上随机密码。
- 登录 6 次失败会触发 10 分钟限流。
- 管理接口校验登录 Cookie、SameSite=Strict 和同源 Origin。
- 图片仅接受 PNG/JPEG/WebP，服务端校验文件头并限制 4MB。
- 访客愿望限制 120 字，并按 IP 限制频率。
- 生产环境必须使用 HTTPS；不要在公网直接开放 3000 端口。
- 没有内置多用户/角色系统，适合自用，不适合公开注册的后台。

## 与 GitHub Pages 的关系

GitHub Pages 上的页面是纯静态演示版，不会运行 `server.py`。  
后台需要一台能运行 Python 的服务器；部署后前台地址会由这台服务器提供。

> 微信里打开自定义域名仍可能受到域名未备案/未认证的风控提示。要稳定在微信内直接打开，需要绑定已备案域名，或改用小程序/公众号承载。
