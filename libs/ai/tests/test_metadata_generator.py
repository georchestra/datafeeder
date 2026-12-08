"""Unit tests for metadata_generator module."""

import json
from typing import Any

from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.runnables import RunnableLambda
from langchain_core.utils.function_calling import convert_to_openai_tool

from ai.metadata_generator import (
    _MAX_PROMPT_KEYWORDS,  # pyright: ignore[reportPrivateUsage]
    describe_attributes,
    format_column_headers,
    format_extra_context_for_prompt,
    format_keywords_for_prompt,
    format_sample,
    format_title_for_prompt,
    generate_metadata,
)
from ai.metadata_generator_models import Thesaurus


def _thesaurus(*labels: str, title: str = "Thesaurus") -> dict[str, Thesaurus]:
    """Build a single-thesaurus keywords mapping from labels."""
    return {title: {"title": title, "kw": [(f"uri/{i}", label) for i, label in enumerate(labels)]}}


class TestPromptFormatting:
    """Tests for the values injected into the prompts."""

    def test_sample(self) -> None:
        assert format_sample(None) == "not available"
        assert format_sample([{"id": 1, "name": "Lyon"}]) == "1, Lyon"
        # The field statistics replace the sample rows
        assert format_sample([{"id": 1}], raw_sample="stats") == "stats"

    def test_column_headers(self) -> None:
        assert format_column_headers(["id", "name"], {"id": "integer"}) == "id (integer), name"

    def test_keywords_deduplicated_and_capped(self) -> None:
        assert format_keywords_for_prompt(None) == ""
        result = format_keywords_for_prompt(
            {**_thesaurus(" water ", "water"), **_thesaurus("forest", title="Other")}
        )
        assert result == "water, forest"
        many = _thesaurus(*(f"kw{i}" for i in range(_MAX_PROMPT_KEYWORDS + 50)))
        assert format_keywords_for_prompt(many).count(", ") + 1 == _MAX_PROMPT_KEYWORDS

    def test_title_priority(self) -> None:
        """The title being edited wins over the chosen one, then the table name."""
        assert format_title_for_prompt("table", "Title", {"title": "Current"}) == "Current"
        assert format_title_for_prompt("table", "Title", None) == "Title"
        assert format_title_for_prompt("table", None, None) == "table"

    def test_extra_context(self) -> None:
        assert format_extra_context_for_prompt(None) == ""
        assert format_extra_context_for_prompt({"région": "Gironde"}) == '{"région": "Gironde"}'


class TestGenerateMetadata:
    """Tests for generate_metadata."""

    def test_falls_back_to_prompted_without_keywords(self) -> None:
        """Without keywords nor topic categories (e.g. GeoNetwork unavailable), the structured
        strategies cannot build their enums: generation must fall back to the prompted strategy."""
        llm = FakeListChatModel(
            responses=[
                json.dumps(
                    {
                        "title": "Rivers",
                        "abstract": "Rivers of the area.",
                        "keywords": ["water"],
                        "topic_categories": ["inlandWaters"],
                    }
                )
            ]
        )
        result = generate_metadata(
            table_name="rivers",
            column_names=["name"],
            llm=llm,
            keywords=None,
            topic_categories=None,
        )
        assert result.title == "Rivers"
        assert result.keywords == ["water"]

    def test_falls_back_to_prompted_without_structured_output(self) -> None:
        """When the LLM answers with plain text instead of calling the output tool,
        LangChain parses None: generation must fall back to the prompted strategy."""

        class NoToolCallChatModel(FakeListChatModel):
            def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
                return RunnableLambda(lambda _: None)

        llm = NoToolCallChatModel(
            responses=[
                json.dumps(
                    {
                        "title": "Rivers",
                        "abstract": "Rivers of the area.",
                        "keywords": ["water"],
                        "topic_categories": ["inlandWaters"],
                    }
                )
            ]
        )
        result = generate_metadata(
            table_name="rivers",
            column_names=["name"],
            llm=llm,
            keywords=_thesaurus("water"),
            topic_categories=["inlandWaters"],
        )
        assert result.title == "Rivers"
        assert result.keywords == ["water"]

    def test_keywords_chosen_from_generated_metadata(self) -> None:
        """The main call asks neither the keywords nor the attributes, which grow its output:
        the keywords are chosen afterwards from the generated title and abstract, among all
        the thesauri, and capped at 12 since a small model may copy every allowed keyword."""
        countries = [f"Country {i:02}" for i in range(30)]
        prompts: dict[str, str] = {}
        schemas: dict[str, dict[str, Any]] = {}

        class StructuredChatModel(FakeListChatModel):
            def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
                def answer(prompt: Any) -> Any:
                    prompts[schema.__name__] = prompt.to_string()
                    schemas[schema.__name__] = convert_to_openai_tool(schema, strict=True)
                    if schema.__name__ == "KeywordModel":
                        # Built without validation, like a provider ignoring maxItems
                        return schema.model_construct(keywords=countries)
                    return schema(
                        title="Bordeaux",
                        abstract="Communes of Bordeaux.",
                        topic_categories=["boundaries"],
                    )

                return RunnableLambda(answer)

        result = generate_metadata(
            table_name="bordeaux",
            column_names=["name"],
            llm=StructuredChatModel(responses=[]),
            keywords={
                **_thesaurus(*countries, title="Regions"),
                **_thesaurus("Hydrographie", title="INSPIRE themes"),
            },
            topic_categories=["boundaries"],
        )
        assert result.title == "Bordeaux"
        assert result.keywords == countries[:12]
        main_properties = schemas["TemplatedModel"]["function"]["parameters"]["properties"]
        assert "keywords" not in main_properties
        assert "attribute_descriptions" not in main_properties
        keyword_properties = schemas["KeywordModel"]["function"]["parameters"]["properties"]
        assert keyword_properties["keywords"]["maxItems"] == 12
        assert '"Regions", "INSPIRE themes"' in prompts["KeywordModel"]
        assert "name" in prompts["KeywordModel"]
        assert "Communes of Bordeaux." in prompts["KeywordModel"]


class TestDescribeAttributes:
    """Tests for describe_attributes."""

    def test_columns_described_in_batches(self) -> None:
        """Each batch only carries its own columns and sample values; a failed batch and
        the names the LLM made up are left out."""
        prompts: list[str] = []

        class StructuredChatModel(FakeListChatModel):
            def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
                def answer(prompt: Any) -> Any:
                    text = prompt.to_string()
                    prompts.append(text)
                    if "code_insee" in text:
                        raise ValueError("LLM error")
                    return schema(
                        attributes=[
                            {"name": "nom", "description": "Nom de la commune"},
                            {"name": "made_up", "description": "Colonne inventée"},
                        ]
                    )

                return RunnableLambda(answer)

        result = describe_attributes(
            title="Communes",
            column_names=["nom", "population", "code_insee"],
            llm=StructuredChatModel(responses=[]),
            column_types={"nom": "string", "population": "integer"},
            sample_rows=[{"nom": "Lyon", "population": 522250, "code_insee": "69123"}],
            batch_size=2,
        )
        assert result == {"nom": "Nom de la commune"}
        assert len(prompts) == 2
        batch_prompt = next(p for p in prompts if "nom (string)" in p)
        assert "population (integer)" in batch_prompt
        assert "Lyon, 522250" in batch_prompt
        assert "69123" not in batch_prompt
