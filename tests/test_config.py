import os
import unittest

from subcent_si_ltd.config import env_bool


class EnvBoolTests(unittest.TestCase):
    def test_true_values(self) -> None:
        for raw in ("1", "true", "TRUE", " yes ", "on"):
            with self.subTest(raw=raw):
                os.environ["FLAG"] = raw
                self.assertTrue(env_bool("FLAG"))

    def test_false_values(self) -> None:
        for raw in ("0", "false", "NO", "off"):
            with self.subTest(raw=raw):
                os.environ["FLAG"] = raw
                self.assertFalse(env_bool("FLAG"))

    def test_unset_uses_default(self) -> None:
        os.environ.pop("FLAG", None)
        self.assertTrue(env_bool("FLAG", default=True))
        self.assertFalse(env_bool("FLAG", default=False))

    def test_unknown_value_uses_default(self) -> None:
        os.environ["FLAG"] = "maybe"
        self.assertTrue(env_bool("FLAG", default=True))


if __name__ == "__main__":
    unittest.main()
