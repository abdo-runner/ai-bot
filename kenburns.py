#!/usr/bin/env python3
"""Ken Burns fallback: image (+optional audio) -> MP4 with slow zoom/pan.
No AI, no network, no cost. Used when the AI video queue is unavailable.

usage: kenburns.py --image IN.jpg --out OUT.mp4 [--seconds 5] [--width 1280 --height 720]
                   [--audio voice.mp3] [--zoom 0.0015] [--fps 25]
"""
import argparse, json, os, subprocess, sys

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seconds", type=float, default=5)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--fps", type=int, default=25)
    ap.add_argument("--zoom", type=float, default=0.0012, help="zoom step per frame")
    ap.add_argument("--audio", default=None)
    a = ap.parse_args()
    if not os.path.exists(a.image):
        sys.exit("missing image: " + a.image)
    frames = max(2, int(round(a.seconds * a.fps)))
    zmax = 1.0 + a.zoom * frames
    vf = (f"scale={a.width*4}:-2,"
          f"zoompan=z='min(zoom+{a.zoom},{zmax:.4f})':d={frames}:"
          f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={a.width}x{a.height}:fps={a.fps},"
          f"format=yuv420p")
    cmd = ["ffmpeg", "-y", "-loop", "1", "-i", a.image]
    if a.audio:
        cmd += ["-i", a.audio]
    cmd += ["-t", f"{a.seconds}", "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "20", "-movflags", "+faststart"]
    if a.audio:
        cmd += ["-c:a", "aac", "-b:a", "128k", "-shortest"]
    cmd += [a.out]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        print("ffmpeg failed:", p.stderr[-800:])
        return 1
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=codec_type,codec_name,width,height,duration:format=duration,size,format_name",
                            "-of", "json", a.out], capture_output=True, text=True)
    print("ok", a.out, "bytes", os.path.getsize(a.out))
    print(probe.stdout.strip())
    return 0

sys.exit(main())
