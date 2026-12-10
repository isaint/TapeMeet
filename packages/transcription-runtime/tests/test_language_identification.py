"""Multi-locale language identification can fail with HTTP 200 and nothing in
the body.

Measured against the live service on the same 20 seconds of Mandarin:
`locales: ["zh-CN"]` returns five phrases, `locales: ["zh-CN", "en-US"]`
returns none with a 200. The generic empty-transcript error that used to
follow blamed the recording, so the user had nothing to change -- the setting
at fault was in their config the whole time.
"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from transcription_queue.core import AzureSpeechProvider, PermanentError

EMPTY = {"combinedPhrases": [{"text": ""}], "phrases": []}
SPOKEN = {"combinedPhrases": [{"text": "先定价"}], "phrases": [{"text": "先定价"}]}


class LanguageIdentificationTests(unittest.TestCase):
    def setUp(self):
        self._dir = TemporaryDirectory()
        self.audio = Path(self._dir.name) / "a.wav"
        self.audio.write_bytes(b"RIFF....WAVE")

    def tearDown(self):
        self._dir.cleanup()

    def _transcribe(self, locales, response):
        # Authentication is outside this test's subject. The old fixture put
        # `api_key: "k"` in the section, but secrets are never read inline:
        # without an explicit mock the provider followed its AAD default and
        # shelled out to the developer's real `az account get-access-token`.
        # A logged-in Mac passed while the clean Linux runner produced seven
        # errors. Response-classification tests must not depend on anybody's
        # Azure session or login Keychain.
        config = {"endpoint": "https://example.invalid", "locales": locales}
        provider = AzureSpeechProvider(config)
        with (mock.patch("transcription_queue.core.request_json",
                         return_value=response),
              mock.patch("transcription_queue.core.auth_headers",
                         return_value={"Authorization": "test"}) as auth):
            result = provider.transcribe(self.audio)
        auth.assert_called_once_with(config, "azure_speech", "Azure Speech")
        return result

    def test_empty_result_with_several_locales_names_language_identification(self):
        with self.assertRaises(PermanentError) as ctx:
            self._transcribe(["zh-CN", "en-US"], EMPTY)
        message = str(ctx.exception)
        # The message has to carry the remedy, not just the symptom: both the
        # setting to change and a value that works.
        self.assertIn("locales", message)
        self.assertIn("zh-CN", message)
        self.assertEqual(ctx.exception.contract_code, "service")

    def test_empty_result_with_one_locale_is_left_alone(self):
        # With a single locale an empty result really is "no speech found".
        # Claiming otherwise would send the user to edit a correct setting.
        self.assertEqual(self._transcribe(["zh-CN"], EMPTY), EMPTY)

    def test_empty_result_with_no_locales_configured_is_left_alone(self):
        self.assertEqual(self._transcribe([], EMPTY), EMPTY)

    def test_a_transcript_with_several_locales_passes_through(self):
        self.assertEqual(self._transcribe(["zh-CN", "en-US"], SPOKEN), SPOKEN)

    def test_speech_only_in_combined_phrases_still_counts(self):
        # The service does not always populate both fields; treating one as
        # authoritative would turn a real transcript into a config error.
        response = {"combinedPhrases": [{"text": "先定价"}], "phrases": []}
        self.assertEqual(self._transcribe(["zh-CN", "en-US"], response), response)

    def test_whitespace_only_text_does_not_count_as_speech(self):
        response = {"combinedPhrases": [{"text": "   "}], "phrases": []}
        with self.assertRaises(PermanentError):
            self._transcribe(["zh-CN", "en-US"], response)

    def test_an_unrecognised_payload_shape_is_left_alone(self):
        # Not our failure to classify: an unfamiliar body is handled by the
        # existing payload-preserving path, which must keep working.
        response = {"somethingElse": 1}
        self.assertEqual(self._transcribe(["zh-CN", "en-US"], response), response)


if __name__ == "__main__":
    unittest.main()
