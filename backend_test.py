#!/usr/bin/env python3
"""
Comprehensive Backend API Testing for AI Chatbot
Tests all CRUD operations, LLM integration, and context memory
"""

import json
import os
import sys
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional
from urllib.parse import quote

import requests

REQUEST_TIMEOUT = 10
CHAT_TIMEOUT = 60


class ChatbotAPITester:
    def __init__(self, base_url: Optional[str] = None):
        resolved_url = base_url or os.environ.get("BACKEND_URL", "http://localhost:8001")
        self.base_url = resolved_url.rstrip("/")
        self.api_base = f"{self.base_url}/api"
        self.tests_run = 0
        self.tests_passed = 0
        self.test_results = []
        self.session_id = None

    @staticmethod
    def _parse_json(response):
        """Safely parse a JSON response body, returning (data, error_message)."""
        try:
            return response.json(), None
        except ValueError:
            return None, "Invalid JSON response"

    def log_test(
        self,
        name: str,
        success: bool,
        details: str = "",
        response_data: Optional[Dict] = None,
    ):
        """Log test results"""
        self.tests_run += 1
        if success:
            self.tests_passed += 1
            status = "✅ PASS"
        else:
            status = "❌ FAIL"

        result = {
            "test_name": name,
            "status": status,
            "success": success,
            "details": details,
            "response_data": response_data,
        }
        self.test_results.append(result)
        print(f"{status} - {name}")
        if details:
            print(f"    Details: {details}")
        if not success and response_data:
            print(f"    Response: {response_data}")

    def test_api_health(self) -> bool:
        """Test basic API connectivity on /api/ and /api/health"""
        try:
            root_response = requests.get(f"{self.api_base}/", timeout=REQUEST_TIMEOUT)
            if root_response.status_code != 200:
                self.log_test(
                    "API Health Check",
                    False,
                    f"/api/ status: {root_response.status_code}",
                    {"text": root_response.text[:300]},
                )
                return False

            root_data, root_error = self._parse_json(root_response)
            if root_error or not isinstance(root_data, dict):
                self.log_test(
                    "API Health Check",
                    False,
                    f"/api/ returned invalid response: {root_error or 'expected JSON object'}",
                )
                return False

            health_response = requests.get(
                f"{self.api_base}/health", timeout=REQUEST_TIMEOUT
            )
            if health_response.status_code != 200:
                self.log_test(
                    "API Health Check",
                    False,
                    f"/api/health status: {health_response.status_code}",
                    {"text": health_response.text[:300]},
                )
                return False

            health_data, health_error = self._parse_json(health_response)
            if health_error or not isinstance(health_data, dict):
                self.log_test(
                    "API Health Check",
                    False,
                    f"/api/health returned invalid response: {health_error or 'expected JSON object'}",
                )
                return False

            if health_data.get("status") != "ok":
                self.log_test(
                    "API Health Check",
                    False,
                    f"/api/health unexpected status: {health_data.get('status')}",
                    health_data,
                )
                return False

            details = f"/api/: {root_data}, /api/health: {health_data}"
            self.log_test("API Health Check", True, details, health_data)
            return True
        except Exception as e:
            self.log_test("API Health Check", False, f"Connection error: {str(e)}")
            return False

    def test_create_session(self) -> bool:
        """Test creating a new chat session"""
        try:
            response = requests.post(
                f"{self.api_base}/chat/sessions", timeout=REQUEST_TIMEOUT
            )
            if response.status_code == 200:
                data, parse_error = self._parse_json(response)
                if parse_error or not isinstance(data, dict):
                    self.log_test(
                        "Create Chat Session",
                        False,
                        parse_error or "Unexpected response format: expected JSON object",
                    )
                    return False
                session_id = data.get("session_id")
                if not isinstance(session_id, str) or not session_id.strip():
                    self.log_test(
                        "Create Chat Session",
                        False,
                        "Response missing valid session_id",
                        data,
                    )
                    return False
                self.session_id = session_id
                details = f"Created session: {self.session_id}"
                self.log_test("Create Chat Session", True, details, data)
                return True
            else:
                self.log_test(
                    "Create Chat Session",
                    False,
                    f"Status: {response.status_code}",
                    {"text": response.text[:300]},
                )
                return False
        except Exception as e:
            self.log_test("Create Chat Session", False, f"Error: {str(e)}")
            return False

    def test_get_sessions(self) -> bool:
        """Test retrieving all chat sessions"""
        try:
            response = requests.get(
                f"{self.api_base}/chat/sessions", timeout=REQUEST_TIMEOUT
            )
            if response.status_code == 200:
                sessions, parse_error = self._parse_json(response)
                if parse_error or not isinstance(sessions, list):
                    self.log_test(
                        "Get Chat Sessions",
                        False,
                        parse_error or "Unexpected response format: expected JSON list",
                    )
                    return False
                details = f"Retrieved {len(sessions)} sessions"
                self.log_test(
                    "Get Chat Sessions", True, details, {"count": len(sessions)}
                )
                return True
            else:
                self.log_test(
                    "Get Chat Sessions",
                    False,
                    f"Status: {response.status_code}",
                    {"text": response.text[:300]},
                )
                return False
        except Exception as e:
            self.log_test("Get Chat Sessions", False, f"Error: {str(e)}")
            return False

    def test_send_message(
        self, message: str, session_id: Optional[str] = None
    ) -> Dict:
        """Test sending a message to the chatbot"""
        try:
            payload = {
                "message": message,
                "session_id": session_id or self.session_id,
            }

            print(f"    Sending message: '{message}'")
            response = requests.post(
                f"{self.api_base}/chat", json=payload, timeout=CHAT_TIMEOUT
            )

            if response.status_code == 200:
                data, parse_error = self._parse_json(response)
                if parse_error or not isinstance(data, dict):
                    self.log_test(
                        "Send Message",
                        False,
                        parse_error or "Unexpected response format: expected JSON object",
                    )
                    return {}
                raw_assistant_msg = data.get("assistant_message")
                if not isinstance(raw_assistant_msg, str):
                    self.log_test(
                        "Send Message",
                        False,
                        "Response missing valid assistant_message",
                        data,
                    )
                    return {}
                assistant_msg = (
                    raw_assistant_msg[:100] + "..."
                    if len(raw_assistant_msg) > 100
                    else raw_assistant_msg
                )
                details = f"AI Response: {assistant_msg}"
                self.log_test("Send Message", True, details, data)
                return data
            else:
                self.log_test(
                    "Send Message",
                    False,
                    f"Status: {response.status_code}",
                    {"text": response.text[:300]},
                )
                return {}
        except Exception as e:
            self.log_test("Send Message", False, f"Error: {str(e)}")
            return {}

    def test_get_messages(self, session_id: str) -> List[Dict]:
        """Test retrieving messages for a session"""
        try:
            encoded_session_id = quote(str(session_id), safe="")
            response = requests.get(
                f"{self.api_base}/chat/sessions/{encoded_session_id}/messages",
                timeout=REQUEST_TIMEOUT,
            )

            if response.status_code == 200:
                messages, parse_error = self._parse_json(response)
                if parse_error or not isinstance(messages, list):
                    self.log_test(
                        "Get Session Messages",
                        False,
                        parse_error or "Unexpected response format: expected JSON list",
                    )
                    return []
                details = f"Retrieved {len(messages)} messages for session {session_id}"
                self.log_test(
                    "Get Session Messages", True, details, {"count": len(messages)}
                )
                return messages
            else:
                self.log_test(
                    "Get Session Messages",
                    False,
                    f"Status: {response.status_code}",
                    {"text": response.text[:300]},
                )
                return []
        except Exception as e:
            self.log_test("Get Session Messages", False, f"Error: {str(e)}")
            return []

    def test_context_memory(self) -> bool:
        """Test multi-turn conversation with context memory"""
        if not self.session_id:
            self.log_test("Context Memory Test", False, "No session available")
            return False

        try:
            # First message - establish context
            print("    Testing context memory with multi-turn conversation...")
            response1 = self.test_send_message("My name is Alice and I love pizza.")
            if not response1:
                return False

            # Wait a moment for processing
            time.sleep(2)

            # Second message - test if AI remembers context
            response2 = self.test_send_message("What's my name and what do I love?")
            if not response2:
                return False

            # Check if AI response contains context from first message
            ai_response = str(response2.get("assistant_message") or "").lower()
            has_name = "alice" in ai_response
            has_preference = "pizza" in ai_response

            success = has_name and has_preference
            details = f"AI remembered name: {has_name}, preference: {has_preference}"
            self.log_test("Context Memory Test", success, details)
            return success

        except Exception as e:
            self.log_test("Context Memory Test", False, f"Error: {str(e)}")
            return False

    def test_delete_session(self, session_id: str) -> bool:
        """Test deleting a chat session"""
        try:
            encoded_session_id = quote(str(session_id), safe="")
            response = requests.delete(
                f"{self.api_base}/chat/sessions/{encoded_session_id}",
                timeout=REQUEST_TIMEOUT,
            )

            if response.status_code == 200:
                data, parse_error = self._parse_json(response)
                if parse_error or not isinstance(data, dict):
                    self.log_test(
                        "Delete Chat Session",
                        False,
                        parse_error or "Unexpected response format: expected JSON object",
                    )
                    return False
                details = f"Deleted session: {session_id}"
                self.log_test("Delete Chat Session", True, details, data)
                return True
            else:
                self.log_test(
                    "Delete Chat Session",
                    False,
                    f"Status: {response.status_code}",
                    {"text": response.text[:300]},
                )
                return False
        except Exception as e:
            self.log_test("Delete Chat Session", False, f"Error: {str(e)}")
            return False

    def test_mongodb_persistence(self) -> bool:
        """Test that data persists in MongoDB"""
        if not self.session_id:
            return False

        try:
            # Send a message
            test_message = "This is a persistence test message"
            response = self.test_send_message(test_message)
            if not response:
                return False

            # Wait for data to be saved
            time.sleep(1)

            # Retrieve messages and verify persistence
            messages = self.test_get_messages(self.session_id)
            if not messages:
                return False

            # Check if our test message is in the retrieved messages
            user_messages = [
                msg
                for msg in messages
                if isinstance(msg, dict) and msg.get("role") == "user"
            ]
            found_message = any(
                isinstance(msg.get("content"), str)
                and test_message in msg.get("content", "")
                for msg in user_messages
            )

            success = found_message
            details = f"Message persisted in MongoDB: {found_message}"
            self.log_test("MongoDB Persistence Test", success, details)
            return success

        except Exception as e:
            self.log_test("MongoDB Persistence Test", False, f"Error: {str(e)}")
            return False

    def run_comprehensive_test(self):
        """Run all tests in sequence"""
        print("🚀 Starting Comprehensive Backend API Testing")
        print("=" * 60)

        # Basic connectivity
        if not self.test_api_health():
            print("❌ API health check failed. Stopping tests.")
            return False

        # Session management tests
        self.test_create_session()
        self.test_get_sessions()

        # Chat functionality tests
        if self.session_id:
            try:
                # Basic message test
                self.test_send_message("Hello! Can you tell me about yourself?")

                # Context memory test
                self.test_context_memory()

                # Persistence test
                self.test_mongodb_persistence()

                # Message retrieval test
                self.test_get_messages(self.session_id)
            finally:
                # Cleanup test
                self.test_delete_session(self.session_id)

        # Print summary
        print("\n" + "=" * 60)
        print("📊 TEST SUMMARY")
        print("=" * 60)
        print(f"Total Tests: {self.tests_run}")
        print(f"Passed: {self.tests_passed}")
        print(f"Failed: {self.tests_run - self.tests_passed}")
        success_rate = (
            (self.tests_passed / self.tests_run) * 100 if self.tests_run > 0 else 0.0
        )
        print(f"Success Rate: {success_rate:.1f}%")

        # Print failed tests
        failed_tests = [test for test in self.test_results if not test.get("success")]
        if failed_tests:
            print("\n❌ FAILED TESTS:")
            for test in failed_tests:
                print(f"  - {test.get('test_name')}: {test.get('details')}")

        return self.tests_passed == self.tests_run


def main():
    """Main test execution"""
    base_url = sys.argv[1] if len(sys.argv) > 1 else None
    tester = ChatbotAPITester(base_url=base_url)
    success = tester.run_comprehensive_test()

    # Save detailed results
    results_path = os.environ.get("TEST_RESULTS_PATH", "backend_test_results.json")
    with open(results_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "total_tests": tester.tests_run,
                "passed_tests": tester.tests_passed,
                "success_rate": (
                    (tester.tests_passed / tester.tests_run) * 100
                    if tester.tests_run > 0
                    else 0
                ),
                "test_results": tester.test_results,
            },
            f,
            indent=2,
        )

    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
