"""The tool set exposed to the harness. Deterministic tools wrap plain code; LLM tools wrap ai.py."""
from . import ai, config, extract, learning
from .harness import tool


@tool("extract_text", {"admin"})
def extract_text(filename, data):
    return extract.extract_text(filename, data)


@tool("extract_concepts", {"admin"})
def extract_concepts(title, content, prev_concepts):
    return ai.extract_concepts(title, content, prev_concepts)


@tool("generate_questions", {"admin"})
def generate_questions(title, concepts):
    return ai.generate_questions(title, concepts, config.QUESTIONS_PER_CONCEPT)


@tool("save_sop_version", {"admin"})
def save_sop_version(sop, number, content, concepts, questions, removed):
    return learning.save_version(sop, number, content, concepts, questions, removed)


@tool("compute_needed_concepts", {"admin", "employee"})
def compute_needed_concepts(user_id, sop, wanted=("pending", "failed")):
    return learning.needed_concepts(user_id, sop, wanted)


@tool("write_lesson", {"admin", "employee"})
def write_lesson(sop_title, concept):
    return ai.write_lesson(sop_title, concept)
