import unittest

import pam_auth


class PamAuthTests(unittest.TestCase):
    def test_prompt_values_do_not_confuse_username_and_password(self):
        username = b"delestage"
        password = b"test-only-password"
        self.assertEqual(
            pam_auth._prompt_value(pam_auth.PAM_PROMPT_ECHO_ON, username, password),
            username,
        )
        self.assertEqual(
            pam_auth._prompt_value(pam_auth.PAM_PROMPT_ECHO_OFF, username, password),
            password,
        )
        self.assertIsNone(
            pam_auth._prompt_value(pam_auth.PAM_TEXT_INFO, username, password)
        )

    def test_empty_password_and_other_username_are_rejected(self):
        self.assertFalse(pam_auth.authenticate("", username="delestage"))
        self.assertFalse(pam_auth.authenticate("test-only-password", username="other"))


if __name__ == "__main__":
    unittest.main()
