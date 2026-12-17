# tests/bdi/test_client.py

"""Unit tests for bdi/_client.py — network mocked via requests-mock, no real B3 calls."""

from __future__ import annotations

from datetime import date

import pytest
import requests

from b3_data_collector.bdi import _client
from b3_data_collector.bdi._client import (
    _BDI_EXPORT_URL,
    build_export_payload,
    fetch_report_csv,
    is_no_result,
)


class TestFetchReportCsv:
    def test_successful_fetch_returns_bytes(
        self, requests_mock, sample_trade_date, sample_csv_bytes
    ):
        requests_mock.post(_BDI_EXPORT_URL, content=sample_csv_bytes)

        result = fetch_report_csv(api_name="DailyAverageStocks", trade_date=sample_trade_date)

        assert result == sample_csv_bytes

    def test_404_returns_none(self, requests_mock, sample_trade_date):
        requests_mock.post(_BDI_EXPORT_URL, status_code=404)

        result = fetch_report_csv(api_name="UnknownReport", trade_date=sample_trade_date)

        assert result is None

    def test_empty_content_returns_none(
        self, requests_mock, sample_trade_date, empty_csv_bytes
    ):
        requests_mock.post(_BDI_EXPORT_URL, content=empty_csv_bytes)

        result = fetch_report_csv(api_name="DailyAverageStocks", trade_date=sample_trade_date)

        assert result is None

    def test_no_result_file_returns_none(self, requests_mock, sample_trade_date):
        # Real shape of a weekend DIover export: description, header, marker.
        content = (
            "\ufeffO DI Over representa o custo do financiamento.\n"
            "Glossário;https://www.b3.com.br/glossario.pdf\n"
            "\n"
            "Número de operações;Volume financeiro;Média;Fator diário;Taxa selic\n"
            "Nenhum resultado"
        ).encode("utf-8")
        requests_mock.post(_BDI_EXPORT_URL, content=content)

        result = fetch_report_csv(api_name="DIover", trade_date=sample_trade_date)

        assert result is None

    def test_no_result_marker_with_crlf_and_footer_returns_none(
        self, requests_mock, sample_trade_date
    ):
        content = b"Header;Col\r\nNenhum resultado\r\nFooter disclaimer\r\n"
        requests_mock.post(_BDI_EXPORT_URL, content=content)

        result = fetch_report_csv(api_name="DIover", trade_date=sample_trade_date)

        assert result is None

    def test_marker_text_inside_a_data_row_is_kept(self, requests_mock, sample_trade_date):
        content = b"Header;Col\nABC;Nenhum resultado\n"
        requests_mock.post(_BDI_EXPORT_URL, content=content)

        result = fetch_report_csv(api_name="DIover", trade_date=sample_trade_date)

        assert result == content

    @pytest.mark.parametrize(
        "content",
        [
            # INDEXES: every section has data except one (IBOVESPA BR+ on every day).
            "\ufeffMostra a trajetória dos índices. \n\nIBOVESPA\n\nComportamento no Dia\n\n"
            "IBOVESPA;Pontos\nAbertura;176.813\nFechamento;176.573\n\n"
            "IBOVESPA BR+\n\nComportamento no Dia\n\nNenhum resultado",
            # PreviaQuadrimestral: a portfolio with rows, the next one empty.
            "\ufeffDistribuição das ações.\n\nIBOVESPA\n\n"
            "Código IF;Ação;Tipo;Quantidade teórica;Participação (%)\n"
            "ALOS3;ALLOS;ON;476.976.044;0,469\n\n"
            "IGCX\n\nCódigo IF;Ação;Tipo;Quantidade teórica;Participação (%)\n"
            "Nenhum resultado",
        ],
        ids=["indexes", "previa"],
    )
    def test_multi_section_file_with_an_empty_section_is_kept(
        self, requests_mock, sample_trade_date, content
    ):
        raw = content.encode("utf-8")
        requests_mock.post(_BDI_EXPORT_URL, content=raw)

        result = fetch_report_csv(api_name="INDEXES", trade_date=sample_trade_date)

        assert result == raw

    def test_server_error_raises_http_error(self, requests_mock, sample_trade_date):
        requests_mock.post(_BDI_EXPORT_URL, status_code=500)

        with pytest.raises(requests.HTTPError):
            fetch_report_csv(api_name="DailyAverageStocks", trade_date=sample_trade_date)

    def test_connection_error_propagates(self, requests_mock, sample_trade_date):
        requests_mock.post(_BDI_EXPORT_URL, exc=requests.exceptions.ConnectionError)

        with pytest.raises(requests.exceptions.RequestException):
            fetch_report_csv(api_name="DailyAverageStocks", trade_date=sample_trade_date)

    def test_sends_correct_payload(
        self, requests_mock, sample_trade_date, sample_csv_bytes
    ):
        """Confirms the POST body matches the B3 API contract exactly."""
        requests_mock.post(_BDI_EXPORT_URL, content=sample_csv_bytes)

        fetch_report_csv(api_name="DailyAverageStocks", trade_date=sample_trade_date)

        sent_json = requests_mock.last_request.json()
        assert sent_json["Name"] == "DailyAverageStocks"
        assert sent_json["Date"] == f"{sample_trade_date:%Y-%m-%d}"
        assert sent_json["FinalDate"] == f"{sample_trade_date:%Y-%m-%d}"

    def test_final_date_requests_a_range(
        self, requests_mock, sample_trade_date, sample_csv_bytes
    ):
        requests_mock.post(_BDI_EXPORT_URL, content=sample_csv_bytes)

        fetch_report_csv(
            api_name="DIover", trade_date=date(1987, 1, 1), final_date=date(1987, 12, 31)
        )

        sent_json = requests_mock.last_request.json()
        assert (sent_json["Date"], sent_json["FinalDate"]) == ("1987-01-01", "1987-12-31")


class TestBuildExportPayload:
    def test_body_matches_the_api_contract(self):
        payload = build_export_payload("DIover", date(1987, 1, 1), date(1987, 12, 31))

        assert payload == {
            "Name": "DIover",
            "Date": "1987-01-01",
            "FinalDate": "1987-12-31",
            "ClientId": "",
            "Filters": {},
        }


class TestIsNoResult:
    """Placeholder detection, on the real shape of each layout."""

    @pytest.mark.parametrize(
        "content",
        [
            # Single table, full layout with footer (instrument registries).
            "\ufeffDescrição.\nGlossário;https://x\n\nA;B\nNenhum resultado\nInformamos que…",
            # Short layout (Sundays 2026-08-16 to 11-29): header and marker only.
            "\ufeffA;B\nNenhum resultado",
            # DIover preamble: two ';' lines, never adjacent.
            "\ufeffO DI Over…\nGlossário;https://x\nAcesse a calculadora do DI em \n"
            "Calculadora de Renda Fixa;https://y\nEsta tabela…\n\nA;B\nNenhum resultado",
            # INDEXES empty day: no ';' at all.
            "\ufeffMostra a trajetória. \n\nIBOVESPA\n\nComportamento no Dia\n\n"
            "Nenhum resultado\n\nComportamento das Ações\n\nNenhum resultado",
            # PreviaQuadrimestral empty day: every header followed by the marker.
            "\ufeffDistribuição.\n\nIBOVESPA\n\nCódigo IF;Ação\nNenhum resultado\n\n"
            "IGCX\n\nCódigo IF;Ação\nNenhum resultado",
            "A;B\r\nNenhum resultado\r\n",
        ],
        ids=["registry", "short", "di-over", "indexes", "previa", "crlf"],
    )
    def test_placeholders(self, content):
        assert is_no_result(content.encode("utf-8"))

    @pytest.mark.parametrize(
        "content",
        [
            "\ufeffDescrição.\nGlossário;https://x\n\nA;B\n1;2",
            "A;B\nABC;Nenhum resultado\n",
            "\ufeffDescrição.\n\nIBOVESPA;Pontos\nAbertura;1\n\nX\n\nNenhum resultado",
            "A;B\r\n1;2\r\n\r\nC;D\r\nNenhum resultado\r\n",
        ],
        ids=["table-with-rows", "marker-inside-a-row", "one-section-with-data", "crlf-sections"],
    )
    def test_files_with_a_data_row(self, content):
        assert not is_no_result(content.encode("utf-8"))


class TestTimeout:
    """Big reports (OpenPositionsEquities, MarginScenarios, Renewals, BTBTrade) take ~55 s at B3
    before the first byte; with 60 s they timed out on most days (2026-12-04 runs)."""

    def test_default_timeout_gives_slow_reports_room(self, monkeypatch, sample_trade_date):
        seen = {}

        class _Resp:
            status_code = 200
            content = b"a;b\n1;2\n" * 4

            def raise_for_status(self):
                pass

        def fake_post(url, json, timeout):
            seen["timeout"] = timeout
            return _Resp()

        monkeypatch.setattr(_client.requests, "post", fake_post)
        _client.fetch_report_csv("OpenPositionsEquities", sample_trade_date)

        assert seen["timeout"] >= 180
