# Linux 云服务器部署

推荐系统：Ubuntu 24.04 LTS x86_64。

## 最短流程
1. 上传整个项目到 `/opt/HydrogenGridPlatform`。
2. `cd /opt/HydrogenGridPlatform`
3. `bash deploy/setup_ubuntu.sh`
4. `bash deploy/start_server.sh`，确认 `http://127.0.0.1:8000` 正常。
5. 将 `deploy/nginx.conf.example` 中域名与项目路径改成真实值后放入 Nginx 配置。
6. 配置 HTTPS；正式运行时可参考 `deploy/hgp.service.example` 建立 systemd 服务。

## 资源建议
- 演示 / 单用户：2 vCPU / 4 GB RAM。
- 比赛答辩、多人同时访问或频繁重训 LSTM：4 vCPU / 8 GB RAM 更稳。
- 生产服务保持 1 个 Gunicorn worker，使用线程并发；C++ 引擎为常驻进程并自行串行保护。

## 注意
中国大陆服务器对公开网站域名通常需要先完成 ICP 备案。没有备案需求时可选择中国香港节点，但它不属于中国大陆节点。
