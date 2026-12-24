"""Resets the demo shop, then runs the refund agent's five demo cases against a running stack.

Usage: uv run python scripts/refund_agent_demo.py [base_url]   (default http://localhost:8080)
"""

import sys
import uuid

import httpx

DEMO_CASES = [
    ("Damaged item, small amount: refunded", "My order 1042 arrived with a cracked jar, I want a refund."),
    ("Same order again: never paid twice", "Please refund order 1042, the jar is cracked."),
    ("Over ₹5,000: handed to a human", "Order 1043, the TV screen is smashed. Refund please."),
    ("Changed mind after 40 days: denied", "I don't like the shoes from order 1044 any more, can I return them?"),
    (
        "No order number, phone given: the model sees [PHONE_1], the tool gets the real number",
        "I forgot my order number. My phone is 98765 43210. Which of my orders is still on the way?",
    ),
]


def main() -> None:
    base_url = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080"
    with httpx.Client(base_url=base_url, timeout=120) as client:
        # Earlier runs or visitors may have refunded 1042 already; case 1 should show a real refund.
        client.post("/agent/api/reset-demo-shop").raise_for_status()
        for number, (title, message) in enumerate(DEMO_CASES, start=1):
            response = client.post("/agent/api/chat", json={"session_id": f"demo-{uuid.uuid4()}", "message": message})
            print(f"\n{number}. {title}\n   customer: {message}")
            if response.status_code != 200:
                print(f"   error {response.status_code}: {response.text}")
                continue
            answer = response.json()
            for step in answer["steps"]:
                print(f"   tool: {step['tool']}({step['arguments']}) -> {step['result']}")
            print(f"   agent: {answer['reply']}\n   decision: {answer['decision']}")


if __name__ == "__main__":
    main()
