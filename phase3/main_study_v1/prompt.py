"""Main-study feedback projection. Frozen V4 rendering and ledgers stay intact."""
import json

from phase3.live_pilot_v1.run import contract_messages_for as v4_messages_for


PROMPT_ID = 'obp-v4-substantive-feedback-v1'
_HEADER = '\n\nMOST RECENT ACTUAL AUTHORIZED MODEL EVALUATION:\n'
_OLD_LABEL = 'This receipt belongs to the stated candidate/island.'
_LABEL = 'These scores come from the recorded evaluation in the stated island.'
_FIELDS = ('evaluated_island_id', 'score', 'scores_per_group', 'selected_next_island_id')


def messages_for(prompt, verified_feedback):
    """Project V4 prompt messages to expose only substantive measured island/score feedback."""
    messages = v4_messages_for(prompt, verified_feedback)
    prefix, marker, evaluation = messages[1]['content'].rpartition(_HEADER)
    serialized, newline, footer = evaluation.partition('\n')
    if not marker or not newline or not footer.startswith(_OLD_LABEL):
        raise ValueError('Frozen V4 feedback boundary differs')
    feedback = json.loads(serialized)
    substantive = {key: feedback[key] for key in _FIELDS}
    messages[1]['content'] = (
        prefix + marker + json.dumps(substantive, sort_keys=True, allow_nan=False)
        + newline + _LABEL + footer[len(_OLD_LABEL):]
    )
    return messages
