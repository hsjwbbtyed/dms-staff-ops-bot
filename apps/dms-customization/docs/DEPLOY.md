# 运营台部署到内部服务器（可在线更新）

思路：服务器上放一份仓库的拷贝 → systemd 常驻运行（只监听本机）→ 前面放 nginx 做 HTTPS 和登录 →
以后更新就是「拉最新代码 + 重启」，一条命令，失败自动回滚。

> 运营台自己**没有登录**，它用的是机器人的 DMS 凭证，谁能打开页面谁就能关单 / 下指令。
> 所以必须放在 nginx 后面（登录 + 只允许内网），不要直接对外开放 8000 端口。

## 要准备的
- 一台 Linux 服务器（有 python3.10+、git、nginx、systemd），能访问 DMS（`dms.gofoexpress.com`）。
- 仓库的读权限：仓库是私有的，服务器上用 **deploy key**（只读）或有读权限的 token。
- DMS 凭证：直接照抄机器人的 `/etc/dms-staff-ops-bot/bot.env` 里的 `DMS_*` 几行（共用同一个 token 来源，别各自登录，会互相顶下线）。

## 第一次安装
```bash
# 在服务器上，用 root：
git clone --branch ops-console <仓库地址> /tmp/oc && sudo bash /tmp/oc/apps/dms-customization/deploy/install.sh <仓库地址> ops-console && rm -rf /tmp/oc
sudo nano /etc/ops-console/console.env            # 填 DMS 凭证，参考 deploy/console.env.example
sudo systemctl enable --now ops-console
curl http://127.0.0.1:8000/api/health             # 应该返回 {"ok":true,"adapter":"dms"}
```
`install.sh` 会：建一个没有登录权限的服务账号 `opsconsole`；把仓库克隆到 `/opt/ops-console`；建 Python 虚拟环境并装依赖；
创建权限 600 的 `/etc/ops-console/console.env`；装好 systemd 服务。审计库放 `/var/lib/ops-console/audit.db`（持久目录）。

## 配 nginx（HTTPS + 登录 + 只允许内网）
```bash
sudo cp /opt/ops-console/apps/dms-customization/deploy/nginx-ops-console.conf /etc/nginx/conf.d/ops-console.conf
sudo nano /etc/nginx/conf.d/ops-console.conf       # 换成你们的域名、证书路径、内网网段
sudo htpasswd -c /etc/nginx/ops-console.htpasswd zhangsan     # 每人一个账号（第一个加 -c，之后别加）
sudo nginx -t && sudo systemctl reload nginx
```
- **操作人 = 登录用户名**：nginx 把登录用户写进 `X-Operator` 并强制覆盖，浏览器自己带的不算数，所以审计日志里是真人，而且不能冒充。
- 想让其他电脑访问：它们打开 `https://<你们的内网域名>`，输入自己的账号即可。

## 以后更新（在线）
```bash
sudo bash /opt/ops-console/apps/dms-customization/deploy/update.sh
```
做了什么：拉分支最新代码（**只快进**：服务器上有人改过文件或历史分叉，会直接报错，不会覆盖）→ 更新依赖 → 重启 →
等服务起来并通过健康检查；**没起来就自动回到更新前的版本**。

回滚到某个版本：`sudo bash /opt/ops-console/apps/dms-customization/deploy/update.sh <提交号>`；
之后再运行不带参数的 `update.sh`，会回到分支最新。

更新什么时候不会打扰用户：重启只需要几秒，页面刷新即可；进行中的批量关单不要在重启时发起。

## 日常
| 想做什么 | 命令 |
|---|---|
| 看日志 | `journalctl -u ops-console -f` |
| 重启 | `sudo systemctl restart ops-console` |
| DMS token 过期（约 7 天，页面提示登录失效） | 更新 `/etc/ops-console/console.env` 里的 `DMS_TOKEN` 再重启；用机器人的 token 插件就不用手动换 |
| 看谁关了什么 | 页面左边「操作日志」，或 `/var/lib/ops-console/audit.db`（SQLite） |
| 加 / 删登录账号 | `sudo htpasswd /etc/nginx/ops-console.htpasswd <名字>` / `sudo htpasswd -D … <名字>` |

## 已经验证过的 / 没验证的
- 已验证：`install.sh` 从仓库克隆、建环境、起服务；`update.sh` 更新、回滚、从回滚状态回到最新；有本地改动或历史分叉时拒绝更新；服务文件通过 `systemd-analyze` 检查。
- **没验证**：在真实服务器上用 systemd + nginx + HTTPS 跑一遍（这里的环境没有 systemd 和 nginx）。第一次部署请留意 `journalctl -u ops-console` 和 `nginx -t` 的输出。

## 学习中心
学习中心是另一个应用（`apps/learning-center`），部署方式类似（uvicorn + nginx），另有视频存储 S3 的配置，目前没有登录，需要单独做。
