import httpx2
from mcp.server import MCPServer

mcp = MCPServer("nbp")

NBP_API = "https://api.nbp.pl/api"


@mcp.tool()
async def kurs_waluty(kod: str, data: str) -> str:
    """Zwraca średni kurs waluty z tabeli A NBP (w PLN) z podanego dnia.

    Args:
        kod: trzyliterowy kod waluty ISO 4217, np. EUR, USD, CHF
        data: dzień w formacie RRRR-MM-DD, np. 2026-03-13

    NBP nie publikuje kursów w weekendy i dni wolne od pracy.
    """
    url = f"{NBP_API}/exchangerates/rates/a/{kod}/{data}/?format=json"

    async with httpx2.AsyncClient() as client:
        odpowiedz = await client.get(url, timeout=30)

    if odpowiedz.status_code == 404:
        return f"Brak kursu {kod} z dnia {data}. To może być dzień wolny albo błędny kod waluty."
    if odpowiedz.status_code != 200:
        return f"Błąd API NBP (kod HTTP {odpowiedz.status_code})."

    dane = odpowiedz.json()
    kurs = dane["rates"][0]["mid"]
    numer_tabeli = dane["rates"][0]["no"]
    return f"Średni kurs {kod} z dnia {data}: {kurs} PLN (tabela NBP {numer_tabeli})."


if __name__ == "__main__":
    mcp.run(transport="stdio")
