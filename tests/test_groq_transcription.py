import unittest
from unittest.mock import patch

import integration.server as server


class GroqTranscriptionTests(unittest.TestCase):
    @patch("groq.Groq")
    def test_sends_supported_audio_to_whisper_turbo(self, groq_client_type):
        client = groq_client_type.return_value
        client.audio.transcriptions.create.return_value.text = "Изображение"

        with patch.object(server, "GROQ_API_KEY", "test-key"):
            transcript = server._groq_transcribe(b"test audio", "audio/wav; codecs=pcm")

        self.assertEqual(transcript, "Изображение")
        groq_client_type.assert_called_once_with(
            api_key="test-key",
            timeout=45.0,
            max_retries=0,
        )
        client.audio.transcriptions.create.assert_called_once_with(
            file=("voice-command.wav", b"test audio", "audio/wav"),
            model="whisper-large-v3-turbo",
            language="ru",
            response_format="json",
            temperature=0.0,
        )

    def test_rejects_unsupported_audio_format(self):
        with self.assertRaisesRegex(ValueError, "unsupported audio type"):
            server._groq_transcribe(b"test audio", "audio/flac")


if __name__ == "__main__":
    unittest.main()
