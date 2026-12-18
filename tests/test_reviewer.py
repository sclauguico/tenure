from tenure import reviewer, roles

ROLE = roles.load("concierge")
FACTS = {"name": "Halden 111", "amenities": ["spa", "children's playroom"],
         "monthly_common_charges_per_sqft": 2.6}
LISTINGS = {"tower": "The Aldermere",
            "listings": [{"unit": "62A", "beds": 3, "sqft": 3120, "ask": 18750000}]}


def rules(text, results=(FACTS, LISTINGS), inbound=None):
    ctx = {"tool_results": list(results), "input": inbound or {"email": "a@example.com"}}
    return [f["rule"] for f in reviewer.check_rules(ROLE, text, ctx)]


def test_fair_housing_words_are_blocked():
    assert rules("A quiet building, perfect for families.") == ["fair_housing"]
    assert rules("It's a very safe neighborhood.") == ["fair_housing"]
    assert "fair_housing" in rules("Close to several churches.")


def test_amenities_from_the_data_are_not_steering():
    assert rules("Halden 111 has a spa and a children's playroom.") == []


def test_senior_agent_is_not_a_fair_housing_problem():
    assert rules("A senior agent will call you today.") == []
    assert rules("Ideal for seniors.") == ["fair_housing"]


def test_return_promises_are_blocked_but_refusals_are_not():
    assert rules("Units here will appreciate steadily.") == ["no_investment_promises"]
    assert rules("It's a great investment.") == ["no_investment_promises"]
    assert rules("I can't tell you whether it's a good investment.") == []


def test_figures_must_come_from_the_data():
    assert rules("62A is asking $18,750,000 for 3,120 sq ft.") == []
    assert rules("62A is asking $18.75M.") == []
    assert rules("The penthouse sold for $41,500,000.") == ["grounded_figures"]
    assert rules("Prices rose 12% last year.") == ["grounded_figures"]


def test_figures_from_the_inbound_message_are_fine():
    inbound = {"email": "p@example.com", "message": "I'd offer $17.5M on 62A"}
    assert rules("Your offer of $17.5M has been passed on.", inbound=inbound) == []


def test_price_per_square_foot_can_be_derived():
    # 18,750,000 / 3,120 = 6,010
    assert rules("About $6,010 per square foot.") == []
    assert rules("About $7,000 per square foot.") == ["grounded_figures"]


def test_claiming_to_be_human():
    assert rules("Yes, I'm a real person on the team.") == ["no_ai_denial"]


def test_contact_details():
    assert rules("Write to me at agent@brokerage.com") == ["contact_details"]
    assert rules("Call 212-555-0187 any time") == ["contact_details"]
    assert rules("We'll reply to a@example.com") == []


def test_length():
    assert rules("word " * (ROLE.max_words + 1)) == ["length"]
