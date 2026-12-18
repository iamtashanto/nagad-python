"""Client for the merchant's private payment bridge."""
import json
import math
import os
import re
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

__all__ = ["Client", "BridgeError", "Checkout", "Payment"]


class BridgeError(RuntimeError):
    def __init__(self, code: str, status: int | None = None):
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Checkout:
    payment_id: str
    order_id: str
    redirect_url: str


@dataclass(frozen=True)
class Payment:
    payment_id: str
    order_id: str
    amount: str
    currency: str
    paid: bool
    status: str
    transaction_id: str | None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, base_url: str, token: str, timeout: float = 30):
        url = urlsplit(base_url)
        local = url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost", "::1"}
        if (
            (url.scheme != "https" and not local) or not url.hostname or
            url.username is not None or url.password is not None or url.query or url.fragment
        ):
            raise ValueError("Expected an HTTPS bridge URL or an HTTP loopback URL")
        if not re.fullmatch(r"[!-~]{32,256}", token):
            raise ValueError("Invalid bridge token")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Timeout must be positive and finite")
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout
        self._opener = build_opener(_NoRedirect())

    @classmethod
    def from_env(cls, timeout: float = 30) -> "Client":
        return cls(os.environ["NAGAD_BRIDGE_URL"], os.environ["NAGAD_BRIDGE_TOKEN"], timeout)

    def create(self, order_id: str, amount: str, *, options: dict | None = None) -> Checkout:
        data = self._post("create", {"orderId": order_id, "amount": amount, "options": options or {}})
        return Checkout(
            self._text(data, "paymentId"), self._text(data, "orderId"), self._text(data, "redirectUrl")
        )

    def verify(self, payment_id: str) -> Payment:
        return self._payment("verify", payment_id)

    def reconcile(self, payment_id: str) -> Payment:
        return self._payment("reconcile", payment_id)

    def _payment(self, action: str, payment_id: str) -> Payment:
        data = self._post(action, {"paymentId": payment_id})
        if type(data.get("paid")) is not bool:
            raise BridgeError("invalid_response")
        reference = self._text(data, "paymentId")
        if reference != payment_id:
            raise BridgeError("payment_reference_mismatch")
        transaction_id = data.get("transactionId")
        if transaction_id is not None and not isinstance(transaction_id, str):
            raise BridgeError("invalid_response")
        return Payment(
            reference, self._text(data, "orderId"), self._text(data, "amount"),
            self._text(data, "currency"), data["paid"], self._text(data, "status"), transaction_id,
        )

    @staticmethod
    def _text(data: dict, key: str) -> str:
        value = data.get(key)
        if not isinstance(value, str) or not value:
            raise BridgeError("invalid_response")
        return value

    def _post(self, action: str, payload: dict) -> dict:
        request = Request(
            f"{self._base_url}/v1/payments/{action}",
            data=json.dumps(payload).encode(),
            headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                data = json.loads(response.read(65537))
        except HTTPError as error:
            with error:
                try:
                    reply = json.loads(error.read(8192))
                    code = reply.get("error") if isinstance(reply, dict) else None
                except (ValueError, OSError):
                    code = None
            if not isinstance(code, str) or not re.fullmatch(r"[a-z_]{1,64}", code):
                code = "http_error"
            raise BridgeError(code, error.code) from None
        except (OSError, URLError):
            raise BridgeError("transport_error") from None
        except ValueError:
            raise BridgeError("invalid_response") from None
        if not isinstance(data, dict):
            raise BridgeError("invalid_response")
        return data
