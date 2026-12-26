#!/bin/sh
# Turns the PNG stills from `build_clips.py --stills` into the JPEGs the carousels use (assets/stills/).
# Same soft glow as the Reel clips, plus a touch more contrast so the stills hold up in the feed.
#   blender -b -P blender/build_clips.py -- --stills --out build/stills --width 1080 --height 1350 --samples 64 --lens-mul 1.1
#   sh blender/encode_stills.sh build/stills
set -e
SRC="${1:-build/stills}"
OUT="assets/stills"
mkdir -p "$OUT"
for png in "$SRC"/*.png; do
  name=$(basename "$png" .png)
  ffmpeg -v error -y -i "$png" \
    -filter_complex "[0]format=gbrp,split[a][b];[b]lutrgb=r='if(gt(val,165),val,0)':g='if(gt(val,165),val,0)':b='if(gt(val,165),val,0)',gblur=sigma=22[g];[a][g]blend=all_mode=screen:all_opacity=0.55,eq=contrast=1.08:saturation=1.12,format=yuvj444p" \
    -q:v 3 "$OUT/$name.jpg"
done
cp "$SRC/points.json" "$OUT/points.json"
echo "encoded $(ls "$OUT"/*.jpg | wc -l | tr -d ' ') stills into $OUT"
