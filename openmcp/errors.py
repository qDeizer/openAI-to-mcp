"""Paketin hata hiyerarşisi. Katmanlar yalnızca bu türleri fırlatır."""


class OpenMCPError(RuntimeError):
    """Kullanıcıya gösterilebilir hata."""


class AuthError(OpenMCPError):
    """Kimlik yok, süresi dolmuş ya da yenilenemiyor."""


class UpstreamError(OpenMCPError):
    """Uzak uç nokta isteği reddetti ya da bozuk yanıt verdi."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class InvalidInput(OpenMCPError, ValueError):
    """Çağıranın verdiği parametre geçersiz."""


class TransportUnavailable(OpenMCPError):
    """Bir taşıma (ör. WebSocket) bu ortamda kullanılamıyor; sıradaki denenebilir."""
