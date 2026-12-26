#!/bin/sh
# Turns the PNG frames from build_clips.py into the MP4 clips the agent uses (assets/clips/<name>.mp4).
# Adds a soft glow (bloom) around the bright parts: LEDs, rings, pads, the logo.
#   sh blender/encode_clips.sh build/clips
set -e
SRC="${1:-build/clips}"
OUT="assets/clips"
mkdir -p "$OUT"
for dir in "$SRC"/*/; do
  name=$(basename "$dir")
  ffmpeg -v error -y -framerate 30 -i "$dir/f_%04d.png" \
    -filter_complex "[0]format=gbrp,split[a][b];[b]lutrgb=r='if(gt(val,165),val,0)':g='if(gt(val,165),val,0)':b='if(gt(val,165),val,0)',gblur=sigma=22[g];[a][g]blend=all_mode=screen:all_opacity=0.55,format=yuv420p" \
    -c:v libx264 -preset slow -crf 20 -movflags +faststart "$OUT/$name.mp4"
  echo "encoded $OUT/$name.mp4"
done
