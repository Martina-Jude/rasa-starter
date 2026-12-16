"""A post-classifier for unmistakable budget queries and edit requests.

Run after DIET and before NLUCommandAdapter. All other predictions remain
untouched, including cancellation. Complete numeric answers bypass intent guessing. Short
affirmations and possible typos carry a context-gated review entity.
"""
import logging
from typing import Any, Dict, List, Text

from rasa.engine.graph import ExecutionContext, GraphComponent
from rasa.engine.recipes.default_recipe import DefaultV1Recipe
from rasa.engine.storage.resource import Resource
from rasa.engine.storage.storage import ModelStorage
from rasa.shared.nlu.training_data.message import Message

from piggybank_nlu.view_rules import is_explicit_budget_lookup
from piggybank_nlu.budget_rules import (
    generic_edit, explicit_base_edit, explicit_split_request,
    create_budget_request, allocation_setup_request,
    affirmative_reply, possible_confirmation_typo, bare_zero_reply, clean,
    confirmation, save_confirmation, generic_split_edit, negative_amount_reply, standalone_amount, parse_base_edit, zero_edit, explicit_cancel,
)

from piggybank_nlu.split_rules import split_request, decline_save, contextual_split_reply, category_reply, permission_reply, decline_pending_change, undo_split_reply

logger = logging.getLogger(__name__)


@DefaultV1Recipe.register(
    DefaultV1Recipe.ComponentType.INTENT_CLASSIFIER, is_trainable=False
)
class ExplicitBudgetViewRouter(GraphComponent):
    @classmethod
    def create(
        cls,
        config: Dict[Text, Any],
        model_storage: ModelStorage,
        resource: Resource,
        execution_context: ExecutionContext,
    ) -> "ExplicitBudgetViewRouter":
        return cls()

    def process(self, messages: List[Message]) -> List[Message]:
        for message in messages:
            text = message.get("text")
            amount = standalone_amount(text)
            base_edit = parse_base_edit(text)
            zero_field = zero_edit(text)
            if explicit_cancel(text):
                intent_name = "simple_budget_answer"
                # Only the active budget collect step accepts either entity.
                # Actions re-check the original message before restoring.
                self.add_local_entity(message, "simple_budget_amount", "cancel")
                self.add_local_entity(message, "simple_budget_review", "cancel")
            elif zero_field and not explicit_base_edit(text):
                intent_name = "simple_budget_answer"
                # The amount handler verifies the named expense is the
                # currently asked field (or an already-entered correction).
                self.add_local_entity(message, "simple_budget_amount", "0")
                self.add_local_entity(message, "simple_budget_review", clean(text))
            elif amount is not None and not bare_zero_reply(text):
                intent_name = "simple_budget_answer"
                # Remove the raw regex extraction so only the canonical value
                # can fill the active amount slot.
                message.set("entities", [e for e in (message.get("entities") or [])
                                         if e.get("entity") != "simple_budget_amount"], add_to_output=True)
                entity = "negative_budget_amount" if amount == "negative" else "canonical_budget_amount"
                self.add_local_entity(message, entity, amount)
            elif undo_split_reply(text):
                intent_name = "simple_budget_answer"
                # Undo is a reply to the active review, not a new edit flow.
                # The review action verifies the original words and history.
                self.add_local_entity(message, "simple_budget_review", "undo")
            elif decline_save(text) or decline_pending_change(text) or contextual_split_reply(text) or permission_reply(text):
                intent_name = "simple_budget_answer"
                self.add_local_entity(message, "simple_budget_review", clean(text))
            elif affirmative_reply(text) or possible_confirmation_typo(text) or confirmation(text) or save_confirmation(text):
                intent_name = "simple_budget_answer"
                # Preserve the ORIGINAL normalized reply, not "yes": the
                # action must distinguish a clear affirmation from a typo.
                self.add_local_entity(message, "simple_budget_review", clean(text))
            elif negative_amount_reply(text) and not explicit_base_edit(text) and not generic_split_edit(text) and not explicit_split_request(text):
                intent_name = "simple_budget_answer"
                self.add_local_entity(message, "negative_budget_amount", "negative")
            elif clean(text) in {"split", "my split", "budget split", "my budget split", "allocations", "my allocations"}:
                intent_name = "other_budget_message"
                self.add_local_entity(message, "budget_split_choice", "split")
            elif bare_zero_reply(text):
                intent_name = "simple_budget_answer"
                self.add_local_entity(message, "zero_budget_amount", "0")
            elif create_budget_request(text):
                intent_name = "request_budget_create"
            elif generic_split_edit(text):
                intent_name = "request_budget_edit"
                self.add_local_entity(message, "budget_split_choice", "split")
            elif generic_edit(text) or explicit_base_edit(text) or split_request(text) or allocation_setup_request(text):
                intent_name = "request_budget_edit"
                # These entities only map inside the edit flow. Never place
                # a named correction into the currently collected expense.
                if base_edit or zero_field:
                    field, value = base_edit or (zero_field, "0")
                    self.add_local_entity(message, "explicit_edit_field", field)
                    if value is not None:
                        self.add_local_entity(message, "explicit_edit_amount", "negative" if value.startswith("-") else value)
            elif is_explicit_budget_lookup(text):
                intent_name = "request_budget_view"
            elif category_reply(text):
                self.add_local_entity(message, "simple_budget_review", clean(text))
                continue
            else:
                continue
            # 1.0 indicates a deterministic rule match, not a statistical
            # estimate from DIET. No financial values are modified here.
            intent = {"name": intent_name, "confidence": 1.0}
            message.set("intent", intent, add_to_output=True)
            message.set("intent_ranking", [intent.copy()], add_to_output=True)
            logger.debug("Explicit budget request matched local rule.")
        return messages

    @staticmethod
    def add_local_entity(message, name, value):
        entities = list(message.get("entities") or [])
        # Replace only the named entity; unrelated extraction remains intact.
        entities = [entity for entity in entities if entity.get("entity") != name]
        entities.append({"entity": name, "value": value,
                         "start": 0, "end": len(message.get("text") or ""),
                         "confidence_entity": 1.0,
                         "extractor": "ExplicitBudgetViewRouter"})
        message.set("entities", entities, add_to_output=True)
