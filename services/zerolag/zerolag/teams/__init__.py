"""Level 9 plan 2: teams. A lead AI employee whose plan names its members: the owner's
existing agents, reused as they are, or new members drafted in the lead's builder
conversation (`projects.team_lead_id`).

Kept free of model imports: the plan model (`builder.prd`) imports the limits from here.
"""

from decimal import Decimal

MAX_TEAM_MEMBERS = 8  # the same as an employee's Can ask list (handoffs.chain.MAX_CAN_ASK)
MAX_NEW_MEMBERS = 4  # new members one team plan may add

TOO_MANY_MEMBERS = f"A team can have at most {MAX_TEAM_MEMBERS} members."
TOO_MANY_NEW = f"A team plan can add at most {MAX_NEW_MEMBERS} new agents at once."
TOO_MANY_DRAFTS = (
    f"This team already has {MAX_TEAM_MEMBERS} planned agents. Drop one from the team plan first."
)
MEMBER_NOT_FOUND = "One of the team's agents wasn't found."
# A collaborator or co-editor can't put the owner's other agents in a team.
OWNER_ADDS_MEMBERS = "Only the agent's owner can add their other agents to a team."
TASK_MEMBER = "Long-running task agents can't join a team yet."
NO_SUCH_DRAFT = "A new team member must be planned with submit_member_plan first."
TEAM_NEEDS_EMPLOYEE = "Only an AI employee can lead a team."
NESTED_TEAM = "A team member can't lead a team of its own."
MEMBER_TEMPLATES = ("chat", "io", "employee")
TEAM_BUILD_FAILED = (
    "{name} couldn't be built: {reason} Members built so far are kept; try again to continue."
)
TEAM_READY = "The team is ready. {lead} can ask {members}."
NEEDS_DEPLOY = "Deploy {names} so {lead} can ask {them_it}."
# A team lead's chat and outside tasks default to this much per task (`teams.limits`).
TEAM_LEAD_USD = Decimal("3.00")
