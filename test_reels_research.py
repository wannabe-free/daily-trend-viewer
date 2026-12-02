import unittest
import importlib.util
import io
import wave
from pathlib import Path
from unittest.mock import patch
import reels_research as r

class WorkerTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec('faster_whisper'), 'Cloud dependencies not installed')
    def test_installed_decoder_accepts_audio(self):
        from faster_whisper.audio import decode_audio
        audio=io.BytesIO()
        with wave.open(audio,'wb') as wav:
            wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(8000)
            wav.writeframes(b'\0\0'*3200)
        audio.seek(0)
        self.assertEqual(len(decode_audio(audio,sampling_rate=16000)),6400)
    def test_media_is_confined_to_known_public_feed(self):
        for url in ['http://localhost/private','https://evil.test/video.mp4',r.MEDIA+'../private',r.MEDIA+'media/no.mp4']:
            with self.assertRaises(ValueError): r.download(url,Path('unused'),'video')
    def test_timestamp_is_explicit(self):
        self.assertEqual(r.timestamp(65.2),'01:05')
    def test_schema_requires_all_seven_criteria(self):
        self.assertEqual(set(r.SCHEMA['properties']['sections']['required']),set(r.FIELDS))
        self.assertNotIn('observed',r.SECTION['properties']['status']['enum'])
    def test_truncated_model_response_is_not_saved(self):
        row={'title':'예시','caption':'자료','group':'N잡','views':200000}
        with patch.object(r,'request_json',return_value={'done_reason':'length'}):
            with self.assertRaisesRegex(ValueError,'TRUNCATED'):r.analyze(row,'00:00 실제 대사',[],[0],30,False)

if __name__=='__main__':unittest.main()
