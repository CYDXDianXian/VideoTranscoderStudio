"""Unit and end-to-end FFmpeg tests for Video Transcoder Studio."""

from __future__ import annotations

import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from main import Api
from transcoder.command_builder import (
    AudioEncodeOptions,
    MuxOptions,
    MuxTrack,
    TranscodeOptions,
    build_audio_command,
    build_ffmpeg_commands,
    build_mux_command,
)
from transcoder.hardware import HardwareDetector
from transcoder.probe import find_binary, probe_media
from transcoder.queue_manager import TaskQueueManager


class CommandBuilderUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.detector = HardwareDetector()

    def test_1pass_abr_and_cbr_flags(self) -> None:
        opts_abr = TranscodeOptions(
            output_format="mp4",
            video_codec="h264",
            rate_control="abr_1pass",
            video_bitrate="3500k",
            hw_accel="cpu",
        )
        cmds, meta = build_ffmpeg_commands("/tmp/in.mp4", "/tmp/out.mp4", opts_abr, self.detector, include_progress=False)
        self.assertEqual(len(cmds), 1)
        self.assertEqual(meta["rate_control"], "abr_1pass")
        self.assertFalse(meta["two_pass"])
        self.assertIn("-b:v", cmds[0])
        self.assertIn("3500k", cmds[0])

        opts_cbr = TranscodeOptions(
            output_format="mp4",
            video_codec="h264",
            rate_control="cbr_1pass",
            video_bitrate="4M",
            hw_accel="cpu",
        )
        cmds_cbr, meta_cbr = build_ffmpeg_commands(
            "/tmp/in.mp4", "/tmp/out.mp4", opts_cbr, self.detector, include_progress=False
        )
        self.assertEqual(len(cmds_cbr), 1)
        self.assertEqual(meta_cbr["rate_control"], "cbr_1pass")
        self.assertIn("-minrate", cmds_cbr[0])
        self.assertIn("-maxrate", cmds_cbr[0])
        self.assertIn("-bufsize", cmds_cbr[0])
        self.assertIn("nal-hrd=cbr:force-cfr=1", cmds_cbr[0])

    def test_2pass_abr_x264_and_x265(self) -> None:
        opts_264 = TranscodeOptions(
            output_format="mkv",
            video_codec="h264",
            rate_control="abr_2pass",
            video_bitrate="2500k",
            audio_codec="flac",
            hw_accel="auto",
        )
        cmds, meta = build_ffmpeg_commands(
            "/tmp/in.mp4",
            "/tmp/out.mkv",
            opts_264,
            self.detector,
            include_progress=False,
            passlog_prefix="/tmp/passlog_test",
        )
        self.assertEqual(len(cmds), 2)
        self.assertTrue(meta["two_pass"])
        self.assertEqual(meta["resolved_backend"], "cpu")
        self.assertIn("-pass", cmds[0])
        self.assertIn("1", cmds[0])
        self.assertIn("-an", cmds[0])
        self.assertIn("-pass", cmds[1])
        self.assertIn("2", cmds[1])
        self.assertIn("flac", cmds[1])

        opts_265 = TranscodeOptions(
            output_format="mp4",
            video_codec="h265",
            rate_control="abr_2pass",
            video_bitrate="2000k",
            audio_codec="alac",
            hw_accel="cpu",
        )
        cmds265, _ = build_ffmpeg_commands(
            "/tmp/in.mp4",
            "/tmp/out.mp4",
            opts_265,
            self.detector,
            include_progress=False,
            passlog_prefix="/tmp/x265_test",
        )
        self.assertEqual(len(cmds265), 2)
        self.assertIn("-x265-stats", cmds265[0])
        self.assertIn("pass=1", cmds265[0])
        self.assertIn("pass=2", cmds265[1])
        self.assertIn("alac", cmds265[1])

    def test_lossless_audio_mp4_pcm_rejected(self) -> None:
        opts = TranscodeOptions(
            output_format="mp4",
            video_codec="h264",
            audio_codec="pcm_s16le",
            hw_accel="cpu",
        )
        with self.assertRaises(ValueError):
            build_ffmpeg_commands("/tmp/in.mp4", "/tmp/out.mp4", opts, self.detector, include_progress=False)

    def test_standalone_audio_commands(self) -> None:
        for fmt, expected_codec in [
            ("flac", "flac"),
            ("alac", "alac"),
            ("wav", "pcm_s24le"),
            ("mp3", "libmp3lame"),
            ("opus", "libopus"),
            ("ogg", "libvorbis"),
            ("wv", "wavpack"),
        ]:
            opts = AudioEncodeOptions(
                output_format=fmt,
                wav_bit_depth=24,
                sample_rate=48000,
                channels=2,
                normalize="loudnorm",
            )
            cmd, meta = build_audio_command("/tmp/in.wav", f"/tmp/out.{opts.file_extension}", opts, include_progress=False)
            self.assertIn("-vn", cmd)
            self.assertIn(expected_codec, cmd)
            self.assertIn("-ar", cmd)
            self.assertIn("48000", cmd)
            self.assertIn("-af", cmd)
            self.assertEqual(meta["resolved_encoder"], expected_codec)

    def test_mux_command_validation_and_mapping(self) -> None:
        opts_mp4 = MuxOptions(
            video_path="/tmp/v.mp4",
            output_format="mp4",
            keep_video_audio=False,
            audio_tracks=[MuxTrack(path="/tmp/a.m4a", language="chi", title="国语", default=True, delay_ms=250)],
            subtitle_tracks=[MuxTrack(path="/tmp/s.srt", language="chi", title="中文字幕", default=True)],
        )
        cmd, meta = build_mux_command(opts_mp4, "/tmp/out.mp4", include_progress=False, validate_files=False)
        self.assertIn("-itsoffset", cmd)
        self.assertIn("0.250", cmd)
        self.assertIn("-c:v", cmd)
        self.assertIn("copy", cmd)
        self.assertIn("-c:s", cmd)
        self.assertIn("mov_text", cmd)
        self.assertEqual(meta["subtitle_codec"], "mov_text")

        # MP4 must reject .sup PGS subtitles
        opts_bad_sup = MuxOptions(
            video_path="/tmp/v.mp4",
            output_format="mp4",
            subtitle_tracks=[MuxTrack(path="/tmp/s.sup")],
        )
        with self.assertRaises(ValueError):
            build_mux_command(opts_bad_sup, "/tmp/out.mp4", include_progress=False, validate_files=False)

        # MP4 must reject WAV copy
        opts_bad_wav = MuxOptions(
            video_path="/tmp/v.mp4",
            output_format="mp4",
            audio_mode="copy",
            audio_tracks=[MuxTrack(path="/tmp/a.wav")],
        )
        with self.assertRaises(ValueError):
            build_mux_command(opts_bad_wav, "/tmp/out.mp4", include_progress=False, validate_files=False)


class EndToEndFFmpegTests(unittest.TestCase):
    """Real end-to-end FFmpeg execution tests through TaskQueueManager."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_dir = Path(tempfile.mkdtemp(prefix="vts_e2e_"))
        cls.ffmpeg = find_binary("ffmpeg")

        cls.sample_video = cls.tmp_dir / "sample.mp4"
        cls.sample_wav = cls.tmp_dir / "sample_audio.wav"
        cls.sample_m4a = cls.tmp_dir / "sample_ext_audio.m4a"
        cls.sample_srt = cls.tmp_dir / "sample.srt"

        # Generate 1.5s synthetic video + sine audio
        subprocess.run(
            [
                cls.ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=duration=1.5:size=320x240:rate=24",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                str(cls.sample_video),
            ],
            check=True,
        )
        # Generate 1.5s standalone WAV
        subprocess.run(
            [
                cls.ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=frequency=660:duration=1.5",
                "-c:a", "pcm_s16le", str(cls.sample_wav),
            ],
            check=True,
        )
        # Generate 1.5s external M4A for muxing
        subprocess.run(
            [
                cls.ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=frequency=880:duration=1.5",
                "-c:a", "aac", "-b:a", "128k", str(cls.sample_m4a),
            ],
            check=True,
        )
        cls.sample_srt.write_text(
            "1\n00:00:00,100 --> 00:00:01,200\nHello Subtitle 测试字幕\n",
            encoding="utf-8",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        import shutil
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def _wait_task(self, qm: TaskQueueManager, task_id: str, timeout: float = 30.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            t = qm.get_task(task_id)
            if t and t.status in ("completed", "failed", "cancelled"):
                return t.to_dict()
            time.sleep(0.1)
        self.fail(f"Task {task_id} timed out")

    def test_e2e_2pass_abr_x264_and_x265_with_lossless_audio(self) -> None:
        out_dir = self.tmp_dir / "out_2pass"
        qm = TaskQueueManager(HardwareDetector(), out_dir, max_workers=2)
        try:
            # 2-pass x264 + FLAC in MKV
            res_264 = qm.submit_tasks(
                [str(self.sample_video)],
                {
                    "output_format": "mkv",
                    "video_codec": "h264",
                    "rate_control": "abr_2pass",
                    "video_bitrate": "600k",
                    "encoder_preset": "ultrafast",
                    "audio_codec": "flac",
                    "hw_accel": "auto",
                },
            )
            t1 = self._wait_task(qm, res_264[0]["id"])
            self.assertEqual(t1["status"], "completed", msg=t1.get("error"))
            self.assertEqual(t1["total_passes"], 2)
            info1 = probe_media(t1["output_path"])
            self.assertEqual(info1["video"]["codec"], "h264")
            self.assertEqual(info1["audio"][0]["codec"], "flac")

            # 2-pass x265 + ALAC in MP4
            res_265 = qm.submit_tasks(
                [str(self.sample_video)],
                {
                    "output_format": "mp4",
                    "video_codec": "h265",
                    "rate_control": "abr_2pass",
                    "video_bitrate": "500k",
                    "encoder_preset": "ultrafast",
                    "audio_codec": "alac",
                    "hw_accel": "cpu",
                },
            )
            t2 = self._wait_task(qm, res_265[0]["id"])
            self.assertEqual(t2["status"], "completed", msg=t2.get("error"))
            info2 = probe_media(t2["output_path"])
            self.assertEqual(info2["video"]["codec"], "hevc")
            self.assertEqual(info2["audio"][0]["codec"], "alac")
        finally:
            qm.shutdown()

    def test_e2e_1pass_abr_and_cbr(self) -> None:
        out_dir = self.tmp_dir / "out_1pass"
        qm = TaskQueueManager(HardwareDetector(), out_dir, max_workers=2)
        try:
            r_abr = qm.submit_tasks(
                [str(self.sample_video)],
                {
                    "output_format": "mp4",
                    "video_codec": "h264",
                    "rate_control": "abr_1pass",
                    "video_bitrate": "800k",
                    "encoder_preset": "ultrafast",
                    "audio_codec": "aac",
                    "hw_accel": "cpu",
                },
            )
            r_cbr = qm.submit_tasks(
                [str(self.sample_video)],
                {
                    "output_format": "mp4",
                    "video_codec": "h264",
                    "rate_control": "cbr_1pass",
                    "video_bitrate": "900k",
                    "encoder_preset": "ultrafast",
                    "audio_codec": "aac",
                    "hw_accel": "cpu",
                },
            )
            t_abr = self._wait_task(qm, r_abr[0]["id"])
            t_cbr = self._wait_task(qm, r_cbr[0]["id"])
            self.assertEqual(t_abr["status"], "completed", msg=t_abr.get("error"))
            self.assertEqual(t_cbr["status"], "completed", msg=t_cbr.get("error"))
        finally:
            qm.shutdown()

    def test_e2e_standalone_audio_encode(self) -> None:
        out_dir = self.tmp_dir / "out_audio"
        qm = TaskQueueManager(HardwareDetector(), out_dir, max_workers=2)
        try:
            cases = [
                ("flac", "flac"),
                ("alac", "alac"),
                ("mp3", "mp3"),
                ("opus", "opus"),
                ("wav", "pcm_s24le"),
            ]
            for fmt, expected_codec in cases:
                res = qm.submit_audio_tasks(
                    [str(self.sample_wav)],
                    {
                        "output_format": fmt,
                        "audio_bitrate": "192k",
                        "wav_bit_depth": 24,
                        "sample_rate": 48000,
                        "channels": 2,
                    },
                )
                t = self._wait_task(qm, res[0]["id"])
                self.assertEqual(t["status"], "completed", msg=f"{fmt}: {t.get('error')}")
                self.assertEqual(t["task_type"], "audio")
                info = probe_media(t["output_path"])
                self.assertFalse(info["has_video"])
                self.assertEqual(info["audio"][0]["codec"], expected_codec)
                self.assertEqual(info["audio"][0]["sample_rate"], 48000)
        finally:
            qm.shutdown()

    def test_e2e_mux_mp4_and_mkv(self) -> None:
        out_dir = self.tmp_dir / "out_mux"
        qm = TaskQueueManager(HardwareDetector(), out_dir, max_workers=2)
        try:
            # Mux into MP4
            t_mp4_sub = qm.submit_mux_task(
                {
                    "video_path": str(self.sample_video),
                    "output_format": "mp4",
                    "output_name": "merged_mp4",
                    "keep_video_audio": False,
                    "audio_mode": "copy",
                    "audio_tracks": [
                        {"path": str(self.sample_m4a), "language": "chi", "title": "国语", "default": True}
                    ],
                    "subtitle_tracks": [
                        {"path": str(self.sample_srt), "language": "chi", "title": "简体中文", "default": True}
                    ],
                }
            )
            t_mp4 = self._wait_task(qm, t_mp4_sub["id"])
            self.assertEqual(t_mp4["status"], "completed", msg=t_mp4.get("error"))
            info_mp4 = probe_media(t_mp4["output_path"])
            self.assertTrue(info_mp4["has_video"])
            self.assertEqual(len(info_mp4["audio"]), 1)
            self.assertEqual(info_mp4["audio"][0]["language"], "chi")
            self.assertEqual(len(info_mp4["subtitles"]), 1)
            self.assertEqual(info_mp4["subtitles"][0]["codec"], "mov_text")

            # Mux into MKV (with lossless WAV audio + SRT subtitle)
            t_mkv_sub = qm.submit_mux_task(
                {
                    "video_path": str(self.sample_video),
                    "output_format": "mkv",
                    "output_name": "merged_mkv",
                    "keep_video_audio": False,
                    "audio_mode": "copy",
                    "audio_tracks": [
                        {"path": str(self.sample_wav), "language": "jpn", "title": "无损音轨", "default": True}
                    ],
                    "subtitle_tracks": [
                        {"path": str(self.sample_srt), "language": "chi", "title": "简体中文", "default": True}
                    ],
                }
            )
            t_mkv = self._wait_task(qm, t_mkv_sub["id"])
            self.assertEqual(t_mkv["status"], "completed", msg=t_mkv.get("error"))
            info_mkv = probe_media(t_mkv["output_path"])
            self.assertTrue(info_mkv["has_video"])
            self.assertEqual(info_mkv["audio"][0]["codec"], "pcm_s16le")
            self.assertEqual(info_mkv["subtitles"][0]["codec"], "subrip")
        finally:
            qm.shutdown()

    def test_resolve_dropped_paths(self) -> None:
        api = Api(max_workers=1)
        try:
            res = api.resolve_dropped_paths({
                "paths": [str(self.sample_video), str(self.sample_wav), str(self.sample_srt)],
                "mode": "mux",
                "recursive": True,
            })
            self.assertEqual(len(res["videos"]), 1)
            self.assertEqual(len(res["audios"]), 1)
            self.assertEqual(len(res["subtitles"]), 1)
            self.assertEqual(res["rejected_count"], 0)

            # Test folder drop expansion
            res_dir = api.resolve_dropped_paths({
                "paths": [str(self.tmp_dir)],
                "mode": "video",
                "recursive": False,
            })
            self.assertGreaterEqual(len(res_dir["videos"]), 1)
        finally:
            api._shutdown()


if __name__ == "__main__":
    unittest.main()
