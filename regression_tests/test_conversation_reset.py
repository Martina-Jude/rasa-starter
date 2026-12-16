import unittest
from unittest.mock import patch, Mock
from app import app


class SessionTests(unittest.TestCase):
    def test_reset_rotates_sender_and_isolates_browsers(self):
        app.config["TESTING"] = True
        first = app.test_client()
        second = app.test_client()
        with patch("app.requests.post") as post:
            response = Mock()
            response.json.return_value = [{"text": "Hi"}]
            post.return_value = response
            self.assertEqual(first.post("/api/conversation").status_code, 200)
            self.assertEqual(first.post("/api/send_message", json={"message": "hi"}).status_code, 200)
            original = post.call_args.kwargs["json"]["sender"]
            first.post("/api/send_message", json={"message": "second"})
            self.assertEqual(post.call_args.kwargs["json"]["sender"], original)
            first.post("/api/conversation/reset")
            first.post("/api/send_message", json={"message": "hi"})
            rotated = post.call_args.kwargs["json"]["sender"]
            self.assertNotEqual(original, rotated)
            second.post("/api/conversation")
            second.post("/api/send_message", json={"message": "hi"})
            self.assertNotIn(post.call_args.kwargs["json"]["sender"], {original, rotated})
            first.post("/api/send_message", json={"message": "hi", "sender": original})
            self.assertEqual(post.call_args.kwargs["json"]["sender"], rotated)

    def test_uninitialized_message_rejected(self):
        self.assertEqual(app.test_client().post("/api/send_message", json={"message": "hi"}).status_code, 409)


if __name__ == "__main__":
    unittest.main()
