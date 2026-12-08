import os
import unittest

from subcent_si_ltd.config import ServiceConfig, env_bool, env_int, env_str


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


class EnvIntTests(unittest.TestCase):
    def test_parses_integer(self) -> None:
        os.environ["NUM"] = " 12 "
        self.assertEqual(env_int("NUM"), 12)

    def test_malformed_uses_default(self) -> None:
        os.environ["NUM"] = "twelve"
        self.assertEqual(env_int("NUM", default=3), 3)

    def test_unset_uses_default(self) -> None:
        os.environ.pop("NUM", None)
        self.assertEqual(env_int("NUM", default=7), 7)


class EnvStrTests(unittest.TestCase):
    def test_reads_value(self) -> None:
        os.environ["NAME"] = "svc"
        self.assertEqual(env_str("NAME"), "svc")

    def test_unset_uses_default(self) -> None:
        os.environ.pop("NAME", None)
        self.assertEqual(env_str("NAME", default="dflt"), "dflt")


class ServiceConfigTests(unittest.TestCase):
    KEYS = (
        "SUBCENT_SERVICE_NAME",
        "SUBCENT_ENABLED",
        "SUBCENT_MAX_RETRIES",
        "SUBCENT_LABELS",
    )

    def setUp(self) -> None:
        for key in self.KEYS:
            os.environ.pop(key, None)

    def tearDown(self) -> None:
        for key in self.KEYS:
            os.environ.pop(key, None)

    def test_defaults_are_fail_closed(self) -> None:
        cfg = ServiceConfig.from_env()
        self.assertFalse(cfg.enabled)
        self.assertEqual(cfg.max_retries, 0)
        self.assertEqual(cfg.labels, ())
        self.assertEqual(cfg.service_name, "subcent-si-ltd")

    def test_reads_environment(self) -> None:
        os.environ["SUBCENT_SERVICE_NAME"] = "billing"
        os.environ["SUBCENT_ENABLED"] = "true"
        os.environ["SUBCENT_MAX_RETRIES"] = "3"
        os.environ["SUBCENT_LABELS"] = " prod , staging, "
        cfg = ServiceConfig.from_env()
        self.assertEqual(cfg.service_name, "billing")
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.max_retries, 3)
        self.assertEqual(cfg.labels, ("prod", "staging"))

    def test_negative_retries_clamped_to_zero(self) -> None:
        os.environ["SUBCENT_MAX_RETRIES"] = "-5"
        self.assertEqual(ServiceConfig.from_env().max_retries, 0)

    def test_custom_prefix(self) -> None:
        os.environ["ACME_ENABLED"] = "yes"
        self.assertTrue(ServiceConfig.from_env(prefix="ACME_").enabled)


if __name__ == "__main__":
    unittest.main()
