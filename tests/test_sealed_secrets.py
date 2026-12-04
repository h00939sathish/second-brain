import unittest

import tests.harness as h
from brain import sealed_secrets as ss


class SealedSecretsTests(unittest.TestCase):
    def setUp(self):
        h.reset_vault()

    def test_seal_open_binds_ref_and_use(self):
        use = {"kind": "http", "url": "https://api.github.com/"}
        ss.put_secret("int:gh", use, "ghp_secret_value")

        val = ss.open_sealed("int:gh", {"kind": "http", "url": "https://api.github.com"})
        self.assertEqual(val, "ghp_secret_value")

        with self.assertRaises(ValueError):
            ss.open_sealed("int:gh", {"kind": "http", "url": "https://evil.example.com"})
        with self.assertRaises(ValueError):
            ss.open_sealed("int:gh", {"kind": "env"})
        with self.assertRaises(KeyError):
            ss.open_sealed("int:other", use)

    def test_held_secret_cannot_be_opened_until_released(self):
        ss.put_secret("int:held", {"kind": "held", "url": "https://api.linear.app"}, "lin_123")
        with self.assertRaises(PermissionError):
            ss.open_sealed("int:held", {"kind": "http", "url": "https://api.linear.app"})

        released_use = ss.release_held("int:held")
        self.assertEqual(released_use, {"kind": "http", "url": "https://api.linear.app"})
        self.assertEqual(
            ss.open_sealed("int:held", {"kind": "http", "url": "https://api.linear.app"}),
            "lin_123",
        )

    def test_rejects_userinfo_and_tampered_ciphertext(self):
        with self.assertRaises(ValueError):
            ss.base_address("https://user:pass@api.github.com")
        ss.put_secret("int:tok", {"kind": "env"}, "secret-val")
        store = ss._load_store()
        env = store["secrets"]["int:tok"]["envelope"]
        tampered = env[:-2] + ("AA" if not env.endswith("AA") else "BB")
        store["secrets"]["int:tok"]["envelope"] = tampered
        ss._save_store(store)
        with self.assertRaises(ValueError):
            ss.open_sealed("int:tok", {"kind": "env"})

    def test_list_secrets_never_leaks_plaintext_and_delete(self):
        ss.put_secret("int:tok", {"kind": "env"}, "super-secret-xyz")
        rows = ss.list_secrets()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ref"], "int:tok")
        self.assertNotIn("super-secret-xyz", str(rows))
        self.assertTrue(ss.delete_secret("int:tok"))
        self.assertFalse(ss.delete_secret("int:tok"))


if __name__ == "__main__":
    unittest.main()
