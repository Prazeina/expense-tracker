"""Changes the chat can make, only after the user clicks Confirm."""
from app import db
from app.categories import is_valid
from app.classifier import PERSONAL_RULES_FILE, add_personal_rule
from app.importer import reclassify


def apply_recategorize(conn, proposal: dict, rules_path=PERSONAL_RULES_FILE) -> str:
    merchant, category, sub = proposal["merchant"], proposal["category"], proposal["subcategory"]
    if not is_valid(category, sub):
        raise ValueError(f"Unknown category/subcategory: {category} / {sub}")
    for tx_id in proposal["ids"]:
        db.update_classification(conn, tx_id, merchant, category, sub, "manual")
    message = f"Changed {len(proposal['ids'])} transaction(s) to {category} › {sub}."
    if proposal["remember"] and proposal["keywords"]:
        for keyword in proposal["keywords"]:
            add_personal_rule(keyword, merchant, category, sub, "manual", path=rules_path)
        updated = reclassify(conn, personal_path=rules_path)
        message += (f" Saved {len(proposal['keywords'])} rule(s) for future statements"
                    + (f", which also updated {updated} other transaction(s)." if updated else "."))
    return message
