#!/bin/bash
# Places video/voice/01.* to 19.* at their start times and writes the finished video.
set -euo pipefail
cd "$(dirname "$0")"
STARTS=(300 10500 20000 29600 37600 43500 51300 59800 70800 82200 92700 100800 105200 116900 123800 133200 138300 147900 161700)
FITS=(9.8 8.7 9.2 7.6 5.5 7.4 8.1 10.4 11.0 10.1 7.7 4.0 11.3 6.5 9.0 4.7 9.2 13.4 6.1)
inputs=(); filter=""; mix=""
for i in "${!STARTS[@]}"; do
  n=$(printf "%02d" $((i + 1)))
  f=$(ls voice/"$n".* 2>/dev/null | head -1 || true)
  [ -n "$f" ] || { echo "Missing voice/$n.mp3"; exit 1; }
  d=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$f")
  awk -v d="$d" -v m="${FITS[$i]}" -v n="$n" 'BEGIN{if(d>m)printf "Line %s is %.1fs but has %.1fs. It may overlap the next line.\n",n,d,m}'
  inputs+=(-i "$f")
  filter+="[$((i + 1)):a]aresample=48000,aformat=channel_layouts=stereo,adelay=${STARTS[$i]}:all=1[a$i];"
  mix+="[a$i]"
done
ffmpeg -v error -y -i sop-learning-explainer.mp4 "${inputs[@]}" \
  -filter_complex "${filter}${mix}amix=inputs=${#STARTS[@]}:normalize=0,loudnorm=I=-16:TP=-1.5,aresample=48000,apad[out]" \
  -map 0:v -map "[out]" -c:v copy -c:a aac -b:a 192k -shortest -movflags +faststart sop-learning-explainer-voiced.mp4
echo "Wrote video/sop-learning-explainer-voiced.mp4"
