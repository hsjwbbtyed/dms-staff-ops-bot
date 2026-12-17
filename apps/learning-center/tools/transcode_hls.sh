#!/usr/bin/env bash
# 把大视频转成 HLS 分片并上传到 S3（私有桶）。之后在后台把课程的视频地址填成 <前缀>/index.m3u8。
#
#   tools/transcode_hls.sh 输入.mp4 video/<课程code>/<语言>          # 只生成到 out/
#   S3_BUCKET=my-bucket tools/transcode_hls.sh 输入.mp4 video/pod-four-steps/zh   # 生成并上传
#
# 为什么要转：普通 MP4 如果索引（moov）在文件末尾，浏览器要下完整个文件才能播；HLS 把视频切成 6 秒一段，
# 播放器只下载正在播的几段，几百 MB / 1 GB 的视频也能秒开、可拖动。
# 只想要单个 MP4 时至少加 -movflags +faststart（索引放到开头，S3 预签名地址支持 Range，可边下边播）。
set -euo pipefail
IN="${1:?输入文件}"; KEY="${2:?目标前缀，如 video/pod-four-steps/zh}"
OUT="out/$KEY"; mkdir -p "$OUT"
ffmpeg -y -i "$IN" \
  -c:v libx264 -preset veryfast -crf 23 -profile:v main -pix_fmt yuv420p \
  -vf "scale='min(1280,iw)':-2" -g 48 -keyint_min 48 -sc_threshold 0 \
  -c:a aac -b:a 128k -ac 2 \
  -hls_time 6 -hls_playlist_type vod -hls_segment_filename "$OUT/seg_%04d.ts" "$OUT/index.m3u8"
echo "HLS -> $OUT/index.m3u8（时长 $(ffprobe -v error -show_entries format=duration -of csv=p=0 "$IN" | cut -d. -f1) 秒，填进课程的 duration_s）"
if [[ -n "${S3_BUCKET:-}" ]]; then
  aws s3 sync "$OUT" "s3://$S3_BUCKET/${S3_PREFIX:-}$KEY" \
    --content-type application/vnd.apple.mpegurl --exclude "*" --include "*.m3u8"
  aws s3 sync "$OUT" "s3://$S3_BUCKET/${S3_PREFIX:-}$KEY" --content-type video/mp2t --exclude "*" --include "*.ts"
  echo "已上传到 s3://$S3_BUCKET/${S3_PREFIX:-}$KEY"
fi
