"""Rebuilds retrieval.jsonl, the labelled retrieval and abstention set.

Synthetic questions written by hand, by the same author as the documents.

Labelling rule:
- answerable: exactly one section states the fact the customer needs; that section id is the label.
- out of scope (label None): no section states that fact, even if the wording sounds like a bakery
  question or shares words with a section.

Splits:
- "dev" may be looked at and tuned against.
- "heldout" was written at the same time and committed before the abstention rule existed. Never
  tune on it, never edit a row to change a score, and never reword documents because of it.
"""
import json
from pathlib import Path

ANSWERABLE = {
    "dev": [
        ("how much for the 8 inch cake", "menu#cakes"),
        ("What cake flavours can I choose from?", "menu#cakes"),
        ("price of a sausage roll please", "menu#pastries"),
        ("How much do a dozen doughnuts cost?", "menu#pastries"),
        ("What do you charge for banana bread?", "menu#pastries"),
        ("How many people will a two tier cake feed?", "menu#serving-sizes"),
        ("Can I mix two flavours in my cupcake box?", "menu#toppings-and-fillings"),
        ("What meat is inside the sausage roll?", "menu#toppings-and-fillings"),
        ("Are there peanuts in your kitchen?", "policies#allergies"),
        ("My son has an egg allergy, is your cake safe for him?", "policies#allergies"),
        ("What is the delivery fee to Tema?", "delivery#areas-and-fees"),
        ("Which areas do you deliver to?", "delivery#areas-and-fees"),
        ("What time of day do deliveries happen?", "delivery#delivery-times"),
        ("Do you deliver to Kumasi? It is not one of your areas.", "delivery#outside-our-areas"),
        ("Can my order come in the morning?", "delivery#time-slots"),
        ("What happens if I am not at home when the driver comes?", "delivery#nobody-available-to-receive"),
        ("I have moved, can I give you a different address?", "delivery#changing-the-address"),
        ("Can my sister pick up the order for me?", "delivery#collecting-from-the-shop"),
        ("How many days before should I order a celebration cake?", "orders#lead-time"),
        ("How much notice for a box of pastries?", "orders#lead-time"),
        ("Can I pay by card?", "orders#payment"),
        ("How much deposit do you need to confirm a cake?", "orders#payment"),
        ("Do I get my money back if I cancel two days before?", "orders#cancellation"),
        ("What details should I send to make an order?", "orders#how-to-place-an-order"),
        ("Can I increase the quantity after ordering?", "orders#changing-an-order"),
        ("Someone asked me for my card PIN, was it you?", "orders#payment-safety"),
        ("Will I get a receipt after paying?", "orders#receipts"),
        ("Something was wrong with my order, what should I send you?", "policies#complaints-and-refunds"),
        ("What time do you close on weekdays?", "policies#opening-hours"),
        ("Do you sell my phone number to other people?", "policies#your-personal-details"),
        ("What do I send for a custom cake design?", "custom-cakes#requesting-a-design"),
        ("Can you write Happy Birthday on the cake?", "custom-cakes#messages-and-toppers"),
        ("Can you put a photo of my dad on the cake?", "custom-cakes#photo-prints"),
        ("How many boxes count as a bulk order?", "bulk-orders#what-counts-as-bulk"),
        ("Is there a discount for a bulk order?", "bulk-orders#quotes-and-discounts"),
        ("Can the receipt carry our company name?", "bulk-orders#company-receipts"),
        ("How long will the cupcakes stay fresh?", "storage#shelf-life"),
        ("Can I freeze the banana bread?", "storage#freezing"),
        ("Are you open on Christmas Day, 25 December?", "holidays#closed-dates"),
        ("How early must I order a cake for Christmas week?", "holidays#christmas-season-notice"),
    ],
    "heldout": [
        ("what does the 6 inch one cost", "menu#cakes"),
        ("Is red velvet one of your cake flavours?", "menu#cakes"),
        ("how much is one cinnamon roll", "menu#pastries"),
        ("Cost of six cupcakes?", "menu#pastries"),
        ("How many slices are in a loaf?", "menu#serving-sizes"),
        ("Which cake size is enough for 14 guests?", "menu#serving-sizes"),
        ("What toppings can the doughnuts have?", "menu#toppings-and-fillings"),
        ("Which icing goes on the carrot cake?", "menu#toppings-and-fillings"),
        ("Can you guarantee the cupcakes have no nuts?", "policies#allergies"),
        ("Do you handle milk and wheat where you bake?", "policies#allergies"),
        ("How much to bring it to East Legon?", "delivery#areas-and-fees"),
        ("Is collection from your shop free of charge?", "delivery#areas-and-fees"),
        ("Can you deliver on a Sunday afternoon?", "delivery#delivery-times"),
        ("I live outside your delivery areas, what can I do?", "delivery#outside-our-areas"),
        ("Can you promise to arrive at exactly 2 pm?", "delivery#time-slots"),
        ("If no one is in to take the parcel, do I pay again?", "delivery#nobody-available-to-receive"),
        ("How late can I change where the order is going?", "delivery#changing-the-address"),
        ("What do I need to say when I come to collect?", "delivery#collecting-from-the-shop"),
        ("How far ahead must I book a two tier cake?", "orders#lead-time"),
        ("Is bank transfer accepted?", "orders#payment"),
        ("When do I pay the rest of the money?", "orders#payment"),
        ("What is your cancellation rule?", "orders#cancellation"),
        ("Is my order confirmed as soon as I send the message?", "orders#how-to-place-an-order"),
        ("I need to move my order to another date, how late can I ask?", "orders#changing-an-order"),
        ("Can I send a cake to my friend as a present?", "orders#ordering-for-someone-else"),
        ("My cake was damaged, will you refund me?", "policies#complaints-and-refunds"),
        ("Are you open on Sundays?", "policies#opening-hours"),
        ("Will you post pictures of my party without asking?", "policies#reviews-and-photos"),
        ("Will I be told the price before you start my custom design?", "custom-cakes#requesting-a-design"),
        ("Are candles included with a cake?", "custom-cakes#messages-and-toppers"),
        ("Until when can I change the design I agreed to?", "custom-cakes#design-changes"),
        ("We are getting married, when should we ask about the cake?", "custom-cakes#wedding-dates"),
        ("How much notice do you need for a bulk order?", "bulk-orders#notice-for-bulk-orders"),
        ("Can you bring waiters and tables for our school event?", "bulk-orders#offices-schools-and-parties"),
        ("Should the cake go in the fridge?", "storage#fridge-and-reheating"),
        ("How do I warm up the sausage rolls?", "storage#fridge-and-reheating"),
        ("How should I transport the cake in my car?", "storage#carrying-it-home"),
        ("Do you work on New Year's Day?", "holidays#closed-dates"),
        ("What are your hours on a public holiday?", "holidays#other-public-holidays"),
        ("How soon are messages sent at night answered?", "shop#replying-to-messages"),
    ],
}

OUT_OF_SCOPE = {
    "dev": [
        "Do you sell pizza?",
        "How much is a meat pie?",
        "Do you bake sourdough bread?",
        "Do you have any sugar free cakes for a diabetic?",
        "How many calories are in one doughnut?",
        "Do you run baking classes at the weekend?",
        "Are you hiring bakers at the moment?",
        "What street is your shop on?",
        "What is your phone number?",
        "Is there parking at the shop?",
        "Do you sell gift vouchers?",
        "Do you give a student discount?",
        "Do you have a mobile app?",
        "Is your kitchen halal certified?",
        "Do you make ice cream cakes?",
        "Do you serve coffee?",
        "Can I order a box of meat pies for Friday?",
        "I would like to order a birthday banner.",
        "Can I book a table for two on Saturday?",
        "Can you fix my laptop?",
    ],
    "heldout": [
        "Do you sell samosas?",
        "What is the price of a croissant?",
        "Can you make a vegan chocolate cake?",
        "Which brand of flour do you use?",
        "Do you have a loyalty card?",
        "Who owns the bakery?",
        "How many years have you been in business?",
        "Can I sit inside and use your wifi?",
        "Do you rent out cake stands?",
        "Do you sell birthday balloons?",
        "Will you open a branch in Takoradi?",
        "Do you offer internships to students?",
        "Can you teach my daughter how to decorate cupcakes?",
        "Do you sell smoothies or fresh juice?",
        "Is your packaging recyclable?",
        "Can I buy your cake recipe?",
        "I want to order jollof rice for 30 people.",
        "Can we order two trays of spring rolls for Monday?",
        "Do you hire out a bouncy castle?",
        "What is the weather like in Accra today?",
    ],
}


def rows() -> list[dict]:
    out = []
    for split in ("dev", "heldout"):
        cases = [(q, source) for q, source in ANSWERABLE[split]] + [(q, None) for q in OUT_OF_SCOPE[split]]
        out += [{"id": f"r-{split}-{n:02}", "split": split, "question": q, "expected": source}
                for n, (q, source) in enumerate(cases, 1)]
    return out


if __name__ == "__main__":
    Path(__file__).with_name("retrieval.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows()), encoding="utf-8", newline="\n")
    print(len(rows()), "cases")
