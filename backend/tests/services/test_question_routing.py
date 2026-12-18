import pytest

from app.services.question_routing import QuestionRoute, classify_question


@pytest.mark.parametrize(
    "question",
    [
        "Hi, what is your name?",
        "What can you help me with?",
        "Explain how this application works",
        "What is machine learning?",
        "What is a database index?",
        "Explain how SQL Server indexes work",
    ],
)
def test_general_questions_do_not_require_a_data_source(question):
    assert classify_question(question) == QuestionRoute.GENERAL


@pytest.mark.parametrize(
    "question",
    [
        "Show recent records",
        "How many rows are in each table?",
        "Which products had the highest revenue last quarter?",
        "Give the names of tables you have access to",
        "What is the name of the ErrorLog table?",
        "Give me top 10 list from Person.Address",
        "Show rows from [Person].[Address]",
        "List customers in the database",
        "Give me list of persons",
        "Give me a list of people",
        "Show me individuals",
        "List 5 addresses located in Bothell",
        "Find nearby locations in Bothell",
        "Which folks live near Bothell?",
    ],
)
def test_clear_data_questions_are_sent_to_the_guarded_sql_path(question):
    assert classify_question(question) == QuestionRoute.DATA


def test_ambiguous_prompt_stays_out_of_database_path():
    assert classify_question("What is a good way to organize a project?") == QuestionRoute.GENERAL


def test_ai_intent_fallback_understands_unfamiliar_data_wording():
    import asyncio

    from app.services.question_routing import classify_question_with_ai

    class Provider:
        last_token_count = 3

        async def complete(self, messages):
            assert "classify its intent only" in messages[0]["content"]
            assert messages[1]["content"] == "Which folks live near Bothell?"
            return "DATA"

        async def aclose(self):
            return None

    route, tokens = asyncio.run(
        classify_question_with_ai("Which folks live near Bothell?", Provider())
    )

    assert route == QuestionRoute.DATA
    assert tokens == 3
