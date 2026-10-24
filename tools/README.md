# tools/ — 裁判文书原始数据下载辅助脚本

README 里第 1 步（下载 102G 原始数据）官方做法是用 `810air.torrent` 走 BT。
本目录的脚本是这套做法的无界面（headless）替代实现，不依赖 qBittorrent /
transmission 等 GUI 或系统包（本机没有 sudo，用 `pip` 装了 libtorrent）。

## 数据是什么

| 项目 | 值 |
| --- | --- |
| info_hash | `3a7559524a1b73f94f2e8d3920583ded2ef24237` |
| 名称 | `裁判文书全量数据（已完成）` |
| 文件数 | 41（1985—2021 每年一个 `xxxx年裁判文书数据.zip` + 4 个说明文件） |
| 总大小 | 94.36 GiB（≈101.3 GB，即 README 说的 102G） |
| piece 大小 | 2 MiB，共 48313 个 piece |
| web seeds | 无（只能靠 tracker / DHT / PeX） |

## 环境注意（本机的实测结论）

* 种子内 20 个 tracker 以及额外探测的 30 个公共 tracker **全部不可达**
  （UDP 超时 / DNS 污染 / HTTP 超时）；
* 唯一应答的引导节点是 `dht.transmissionbt.com:6881`，所以**靠 DHT 找 peer**；
* peer 基本都是国内 IPv4/IPv6 节点，很多 TCP 连不上（NAT），需要耐心等
  DHT/PeX 逐步扩大 peer 数；实测起步 1 个 peer / ~0.2 MB/s，
  几十分钟后稳定在 2–5 个 peer、瞬时 2–11 MB/s，**平均约 5 MB/s**
  （94.36 GiB 约 5 小时下完）。

## 用法

```bash
# 一次性准备（已做过）
python3 -m venv .venv-torrent
.venv-torrent/bin/pip install libtorrent

# 启动下载（后台）
cd /mnt/data/github/cases
setsid nohup .venv-torrent/bin/python tools/download_torrent.py \
    810air.torrent '裁判文书全量数据（已完成）' \
    --state-dir tools/state --interval 30 > tools/dl.log 2>&1 &

# 看进度
tail -f tools/dl.log            # 每 30s 一行 state=... progress=... dl=...
grep 'state=' tools/dl.log | tail -5
.venv-torrent/bin/python tools/verify_data.py 810air.torrent '裁判文书全量数据（已完成）'

# 停止（会写 resume 文件，下次继续）
pkill -f download_torrent.py
```

中断后重跑同一条命令即可续传：断点信息在 `tools/state/810air.resume`
（每 5 分钟自动保存一次）和 `tools/state/session.state`（DHT 节点缓存）。

### 卡在最后几个 piece 怎么办

本种子的 1985—1994、2004 这 11 个小文件（合计才 ~8 MB）位于种子文件头部，
它们的 piece 往往在全 swarm 里最稀有，常见现象是进度到 99%+ 后不动。
处理办法（按顺序试）：

1. 先等 10—20 分钟，DHT/PeX 会带入新 peer；
2. 让下载进程带着**新代码**重启（watchdog 会在 60s 内自动拉起）：
   `pkill -f download_torrent.py`；
3. 对新的 pid 发信号：`kill -USR1 $(pgrep -f download_torrent.py)` —
   会把未完成的零碎文件优先级提到 7 并打开 `set_sequential_download`，
   强制按顺序优先拉头部 piece。

> ⚠️ `kill -USR1` 只对**已安装信号处理的新代码**有效。旧代码（信号处理是后加的）
> 收到 USR1 会按默认行为**直接终止**进程，且不会走 finally 保存 resume，
> 最多丢 5 分钟进度。所以第 2 步（先重启）不能省。

其它脚本：

* `inspect_torrent.py` — 解析种子（纯标准库 bdecode），列出文件与大小；
* `tracker_probe.py` / `tracker_scan.py` — 探测 tracker / DHT 是否可达、
  是否有 seeder；
* `verify_data.py` — 对照种子检查落盘文件是否齐全（注意 libtorrent 会预分配
  稀疏文件，所以判断完成要看真实占用 `st_blocks`，脚本已处理）；
* `status.py` / `watchdog.sh` — 汇总日志里的最新进度、剩余量与 ETA；
  看护进程（下载进程退出且未 COMPLETE 时自动重启，见到 COMPLETE 自动退出）；
* `recheck_torrent.py` — 让 libtorrent 把每个 piece 重新哈希校验（比只比字节数强，
  能发现内容被改坏；实测：完好 → 退出码 0；改坏 1 字节 → 退出码 2）；
* `make_test_torrent.py` — 纯标准库造一个多文件小种子，用来自测上面两个校验脚本；
* `finalize_data.sh` — 无人值守收尾：等 COMPLETE → 停 watchdog 并等下载进程退出 →
  `recheck_torrent.py` piece 哈希复核 → `verify_data.py` 尺寸核对 →
  把嵌套目录上移一层；任一校验失败就不会动文件；
* `run_pipeline.sh` — 下载完成后跑 README 第 2/3 步（convert + index）；
* `serve_after.sh` — 等 `run_pipeline.sh` 结束且报告成功，就自动起
  `target/release/main config.toml` 并用 `/api/search?search=合同` 自检；
* `setup_rust.sh` — 装 rustup/cargo（见下）；
* `lt_smoke.py` / `lt_settings_probe.py` / `lt_tracker_probe.py` — libtorrent
  2.1 Python 绑定的 API 探针（2.1 与旧版差异很大，全部实测踩过：
  `alert_category` / `torrent_flags` 改名、`h.trackers()` 返回 dict、
  `add_tracker` 需要 dict、`file_storage.add_file()` 没有 `num_files=` 参数、
  `torrent_info` 只有 `total_size()` 没有 `total_wanted()`、
  `torrent_status` 没有 `need_verify` 且 `checking_files` 是**状态字符串**
  （要拿 `st.state` 比），`seeds_in_swarm` 在没有 tracker scrape 时是
  **-1（未知）而不是 0**）。

## 落盘位置与 config.toml

libtorrent 会把多文件种子的内容放进 `save_path/<种子名>/`，所以现在文件在

```
裁判文书全量数据（已完成）/裁判文书全量数据（已完成）/*.zip
```

而 `src/bin/convert.rs` 只 `read_dir(raw_data_path)` 一层并挑 `.zip`，所以两种做法任选：

1. 下载完成后把内层目录内容上移一层（保持 config.toml 不变）：

   ```bash
   cd '裁判文书全量数据（已完成）'
   mv 裁判文书全量数据（已完成）/* .
   rmdir 裁判文书全量数据（已完成）
   ```

2. 或者把 config.toml 改成嵌套路径：

   ```toml
   raw_data_path = "裁判文书全量数据（已完成）/裁判文书全量数据（已完成）"
   ```

> 种子还包含 `不良资产知识星球邀请链接*`、`数据说明.txt` 等无关文件，
> `convert` 只读 `.zip`，可以不管。

## 第 2/3 步（入库 + 索引）：本机已备好并验证过

Rust 已装在 `/mnt/data/rust`（rustup + stable **1.99.1**，满足 `rust-version = 1.92`）：

```bash
bash tools/setup_rust.sh            # 幂等；rustup 走 rsproxy.cn
export RUSTUP_HOME=/mnt/data/rust/rustup CARGO_HOME=/mnt/data/rust/cargo
export PATH="$CARGO_HOME/bin:$PATH"
```

要点（都已实测）：

* rustup 分发走 `https://rsproxy.cn`（`static.rust-lang.org` 侧不稳）；
* **crates.io 本身可直连**（`index.crates.io`、`static.crates.io` 都是 200），
  所以 `setup_rust.sh` 只在探测不通时才写 rsproxy 镜像配置——rsproxy 的
  sparse 索引缺包（`askama` 直接 404），盲目用镜像会 `no matching package`；
* 上游代码与 `zip 9.x` 不兼容：`ZipFile::name()` 现在返回
  `Result<Cow<'_, str>, ZipError>`，`src/bin/convert.rs` 里已做最小适配
  （这是唯一需要的源码改动；`Cargo.lock` 保持上游的 `zip 9.0.5`）。
  改前先试 `cargo update -p zip --precise 9.0.0` 是没用的，9.0.0 同样返回 Result；
* 三个二进制已编好：`target/release/{main,convert,index}`；
* 全链路已用假数据（一个含 CSV 的小 zip）跑通：
  `convert` 入库 → `index` 建索引 → `main` 起服务，
  `GET /api/search?search=合同` 返回 `total:1`，`GET /case/1` 正常渲染
  （注意查询参数是 `search=`，不是 `q=`）。

数据下载完成后一条龙（本次就是这么跑的，全自动）：

```bash
# 收尾 + 入库 + 索引 + 起服务，一条链
setsid nohup bash -c 'bash tools/finalize_data.sh && bash tools/run_pipeline.sh' \
    > tools/deploy.log 2>&1 &
setsid nohup bash tools/serve_after.sh > tools/serve_after.log 2>&1 &
tail -f tools/deploy.log          # convert/index 的进度
tail -f tools/serve_after.log     # 索引完后自动起服务的结果
```

实测耗时（32 核 / 125G 内存 / NVMe）：

| 步骤 | 实测 |
| --- | --- |
| piece 全量哈希复核（94.36 GiB / 48313 pieces） | **65 秒**（libtorrent 多线程校验） |
| 尺寸核对 + flatten | 秒级 |
| convert（→ fjall，~200G） | **约 2 小时**（约 14k 条/秒，文书总数 8500 万+） |
| index（→ tantivy，~15.5G） | 数小时 |

上游 README 的两条注意事项值得记住：`convert` 中断后**可以续**；`index` 中断后
必须**删掉 `index_path` 里的文件重来**，所以别在 index 中途重启它。

服务地址取自 `config.toml` 的 `addr`（本机现为 `0.0.0.0:5000`，即监听所有网卡，
程序本身没有鉴权，局域网内任何人都能访问）。`serve_after.sh` 会从 `config.toml`
读这个地址来做自检，绑 `0.0.0.0` 时它固定用 `127.0.0.1` 探测。

`run_pipeline.sh` 在下载未完成时会拒绝启动（`convert` 按遍历顺序给每条文书
编号，喂半成品 zip 不合适）。

磁盘预算：原始数据 94 GiB + fjall 库 ~200G + 索引 ~15.5G（全全文索引 ~150G）；
`/mnt/data` 可用 ~5.2T，根分区只剩 ~89G，所以 Rust 工具链与所有数据都必须留在 `/mnt/data`。
