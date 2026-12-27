# TVBox 多线路直播列表

为小米电视 MiTV-ASTP0 维护的 M3U 列表。最新的线路数、节目单日期、分辨率和缺源频道见 [检查报告](CHECK_REPORT.md)。带日期的旧报告仅记录当时的验证结果。

## 电视订阅

将下列链接填入 TVBox 的直播源。已使用同一路径的电视可继续使用原订阅。

```text
https://gh-proxy.com/https://raw.githubusercontent.com/NotYoungLang/tvbox-live-simple/main/live_simple.m3u?v=3
```

节目单地址写在 [live_simple.m3u](live_simple.m3u) 首行的 `x-tvg-url`。如果播放器设置中单独填写过 EPG 地址，该设置可能优先于列表。请以检查报告记录的地址为准。

## 检查规则

- 北京时间每天 08:00、20:00 计划执行，实际启动时间可能延后。支持在 [Actions](https://github.com/NotYoungLang/tvbox-live-simple/actions/workflows/auto-check.yml) 手动运行。勾选 `monitor_only` 可只在任务摘要中查看结果。
- 从 best-fan、iptv-org、ChinaIPTV 和 suxuang 获取同名候选。过滤黑名单、非公网地址和重复主机。保留 [备源池](live_result.m3u)，本次新增的候选需通过视频验证。备源池是历史候选集合，其中的地址可能已经失效。
- 分别检查 HLS 主清单、媒体清单和视频样本。程序最多读取一个分片的前 512 KiB，由 FFmpeg 从内存解码一帧。只记录分辨率，不保存音视频。无法解码的封装、加密流、网络超时和区域限制都会影响结果。未做自动台标核对。
- 央视和卫视每频道目标为 3 个不同主机，普通频道为 2 个，上限 4 个。央视只接纳实测至少 1920×1080 的新线路。排序优先 3840×2160 及以上，其次 1920×1080 及以上，再按解码和清单状态排序。画质标记按每条线路的测量值单独生成。
- 缺少替代线路时可保留未确认的旧地址供本地复测，报告单列验证结果。若某央视频道只剩低于门槛的地址，保留其中一条并明示不达标。频道将消失、列表无法解析、生成结果不稳定或大量解码失败时中止发布。
- XMLTV 对比两个候选源当天实际有节目的频道，优先覆盖央视和卫视，再考虑节目日期及总覆盖数。两个候选都失败时保留前一地址并告警。名称相近的频道仍需人工核对。

## 本地维护

需要 Python 3.11 或更高版本和 FFmpeg。仅使用 Python 标准库。FFmpeg 可通过 PATH 或 `FFMPEG` 环境变量指定。首次运行推荐先做离线测试，再生成预览。

```sh
python -m unittest -v
python make_live_simple.py
```

预览输出为 `preview_live_simple.m3u` 和 `preview_CHECK_REPORT.md`，不会覆盖正式列表。运行 `python check_channels.py` 会更新两份列表和报告。设置环境变量 `AUTO_REPAIR=0` 只写报告，不修改两份列表。工作流只发布这三份生成文件，遇到主分支并发变更时停止推送。

## 数据来源

- [best-fan](https://github.com/best-fan/iptv-sources) · [iptv-org](https://github.com/iptv-org/iptv) · [ChinaIPTV](https://github.com/hujingguang/ChinaIPTV) · [suxuang](https://github.com/suxuang/myIPTV)
- [Fanmingming XMLTV](https://live.fanmingming.com/e.xml) · [112114 XMLTV](https://epg.112114.xyz/pp.xml.gz)

列表仅引用第三方公开地址。频道可用性和节目内容取决于上游及使用地区。
