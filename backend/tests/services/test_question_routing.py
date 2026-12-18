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
    ],
)
def test_clear_data_questions_are_sent_to_the_guarded_sql_path(question):
    assert classify_question(question) == QuestionRoute.DATA


def test_ambiguous_prompt_stays_out_of_database_path():
    assert classify_question("What is a good way to organize a project?") == QuestionRoute.GENERAL
