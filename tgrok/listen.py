"""本地拆解媒体的子进程：python -m tgrok.listen 模型 秒数，从标准输入读文件，往标准输出写 JSON。

从视频里均匀截几帧；声音在模型留空时抽出来压成 ogg，否则用 faster-whisper 把说话转成文字。
单独起进程：模型占几百 MB 内存，用完就还；卡住了能直接杀掉。
由 viewer 调用，不导入 bot 的其他模块。
"""

import base64
import io
import json
import os
import sys
import time

import av

SAMPLE_RATE = 16000
MAX_AUDIO_SECONDS = 1200  # 更长的只解码前面这些，免得占太多内存
FRAMES = 8
FRAME_SIDE = 768  # 截图长边的像素


def pcm(data: bytes):
    """音轨解码成 Whisper 要的 16kHz 单声道浮点数组；没有音轨返回 None。"""
    import numpy as np

    chunks, samples = [], 0
    with av.open(io.BytesIO(data)) as container:
        if not container.streams.audio:
            return None
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(audio=0):
            for part in resampler.resample(frame):
                chunks.append(part.to_ndarray())
                samples += part.samples
            if samples >= MAX_AUDIO_SECONDS * SAMPLE_RATE:
                break
        chunks += [part.to_ndarray() for part in resampler.resample(None)]
    return np.concatenate(chunks, axis=1)[0].astype(np.float32) / 32768 if chunks else None


def ogg(data: bytes) -> tuple[bytes, bool]:
    """音轨压成单声道 Opus（各种来源统一成一种格式，也小），返回（内容, 是否太长被截掉）；没有音轨返回空。"""
    out, samples, rate = io.BytesIO(), 0, 48000
    with av.open(io.BytesIO(data)) as container:
        if not container.streams.audio:
            return b"", False
        resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
        with av.open(out, "w", format="ogg") as box:
            stream = box.add_stream("libopus", rate=rate, layout="mono")
            stream.codec_context.bit_rate = 48000
            for frame in container.decode(audio=0):
                for part in resampler.resample(frame):
                    box.mux(stream.encode(part))
                    samples += part.samples
                if samples >= MAX_AUDIO_SECONDS * rate:
                    break
            for part in resampler.resample(None):
                box.mux(stream.encode(part))
            box.mux(stream.encode(None))
    return (out.getvalue() if samples else b""), samples >= MAX_AUDIO_SECONDS * rate


def frames(data: bytes) -> list[tuple[int, str]]:
    """均匀截几帧，返回（第几秒, JPEG 的 base64）；没有画面返回空列表。"""
    out: list[tuple[int, str]] = []
    with av.open(io.BytesIO(data)) as container:
        if not container.streams.video:
            return []
        stream = container.streams.video[0]
        seconds = (container.duration or 0) / av.time_base
        count = FRAMES if seconds > 2 else 2 if seconds else 1
        for i in range(count):
            container.seek(int(seconds * (i + 0.5) / count * av.time_base))
            frame = next(container.decode(stream), None)
            if frame is None:
                continue
            image = frame.to_image()
            image.thumbnail((FRAME_SIDE, FRAME_SIDE))
            buffer = io.BytesIO()
            image.save(buffer, "JPEG", quality=80)
            out.append((int(frame.time or 0), base64.b64encode(buffer.getvalue()).decode()))
    return out


def transcribe(audio, model: str, budget: float) -> tuple[list[tuple[int, str]], bool]:
    """返回（[(第几秒, 一句话)], 是否因为时间不够没听完）。"""
    from faster_whisper import WhisperModel

    deadline = time.monotonic() + budget
    whisper = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=max(1, (os.cpu_count() or 2) - 1))
    segments, _ = whisper.transcribe(audio, vad_filter=True, beam_size=2)
    said = []
    for segment in segments:  # 边迭代边转写
        said.append((int(segment.start), segment.text.strip()))
        if time.monotonic() > deadline:
            return said, True
    return said, len(audio) >= MAX_AUDIO_SECONDS * SAMPLE_RATE


def main() -> None:
    if hasattr(os, "nice"):
        os.nice(10)  # 让着 bot 和同机的其他服务
    data, model = sys.stdin.buffer.read(), sys.argv[1]
    out = {"speech": [], "sound": "", "cut": False, "frames": frames(data)}
    if model:
        audio = pcm(data)
        out["audio"] = audio is not None
        if audio is not None:
            out["speech"], out["cut"] = transcribe(audio, model, float(sys.argv[2]))
    else:
        sound, out["cut"] = ogg(data)
        out["audio"], out["sound"] = bool(sound), base64.b64encode(sound).decode()
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()
