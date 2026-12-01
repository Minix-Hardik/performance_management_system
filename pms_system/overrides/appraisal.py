# pyrefly: ignore [missing-import]
import frappe
# pyrefly: ignore [missing-import]
from frappe.utils import flt
# pyrefly: ignore [missing-import]
from frappe.query_builder.functions import Avg
# pyrefly: ignore [missing-import]
from hrms.hr.doctype.appraisal.appraisal import Appraisal


def custom_set_goal_score(self, update=False):

    Goal = frappe.qb.DocType("Goal")

    for kra in self.appraisal_kra:

        # IMPORTANT:
        # removed parent_goal condition
        avg_goal_completion = (
            frappe.qb.from_(Goal)
            .select(Avg(Goal.progress).as_("avg_goal_completion"))
            .where(
                (Goal.kra == kra.kra)
                & (Goal.employee == self.employee)
                & (Goal.status != "Archived")
                & (Goal.appraisal_cycle == self.appraisal_cycle)
                & (Goal.is_group == 0)
            )
        ).run()[0][0]

        kra.goal_completion = flt(
            avg_goal_completion,
            kra.precision("goal_completion")
        )

        # YOUR CUSTOM CALCULATION: (Goal Completion * Weight) / 100
        kra.goal_score = flt(
            (kra.goal_completion * kra.per_weightage) / 100.0,
            kra.precision("goal_score")
        )

        if update:
            kra.db_update()

    self.calculate_total_score()

    if update:
        self.calculate_final_score()
        self.db_update()

    return self


def custom_calculate_total_score(self):
    total_weightage, total = 0, 0
    if self.rate_goals_manually:
        for entry in self.goals:
            if flt(entry.score) > 5:
                frappe.throw(frappe._("Row {0}: Goal Score cannot be greater than 5").format(entry.idx))

            entry.score_earned = flt(entry.score) * flt(entry.per_weightage) / 100
            total += flt(entry.score_earned)
            total_weightage += flt(entry.per_weightage)
    else:
        for entry in self.appraisal_kra:
            score = flt(entry.goal_score or 0)
            total += score
            total_weightage += flt(entry.per_weightage or 0)

        self.goal_score_percentage = flt(total, self.precision("goal_score_percentage"))

    if total_weightage and flt(total_weightage, 2) != 100.0:
        frappe.throw(
            frappe._("Total weightage for all {0} must add up to 100. Currently, it is {1}%").format(
                frappe._("Goals") if self.rate_goals_manually else frappe._("KRAs"), total_weightage
            ),
            title=frappe._("Incorrect Weightage Allocation"),
        )

    self.total_score = flt(total, self.precision("total_score"))


def custom_calculate_final_score(self):
    total_weightage, total = 0, 0
    if self.rate_goals_manually:
        for entry in self.goals:
            entry.score_earned = flt(entry.score) * flt(entry.per_weightage) / 100
            total += flt(entry.score_earned)
            total_weightage += flt(entry.per_weightage)
    else:
        for entry in self.appraisal_kra:
            score = flt(entry.goal_score or 0)
            total += score
            total_weightage += flt(entry.per_weightage or 0)

    if total_weightage > 0:
        self.final_score = flt(total, self.precision("final_score"))
        self.total_score = flt(total, self.precision("total_score"))


# OVERRIDE
Appraisal.set_goal_score = custom_set_goal_score
Appraisal.calculate_total_score = custom_calculate_total_score
Appraisal.calculate_final_score = custom_calculate_final_score

# Store original validate
original_validate = Appraisal.validate


def custom_validate(self):
    # Call original validate
    original_validate(self)

    # Calculate previous and cumulative self scores (only in draft, not after submitted)
    if self.docstatus == 0 and self.employee:
        prev_data = get_previous_self_scores(
            self.employee,
            current_appraisal=self.name,
            start_date=self.start_date,
            company=self.company,
        )
        prev_list = prev_data.get("previous_appraisals") or []
        prev_scores = [flt(a.get("self_score")) for a in prev_list if a.get("self_score") is not None]
        has_prev_field = self.meta.has_field("custom_previous_self_score")
        has_cum_field = self.meta.has_field("custom_cumulative_self_score")

        if prev_scores:
            prev_avg = flt(sum(prev_scores) / len(prev_scores), 3)
            if has_prev_field:
                self.custom_previous_self_score = prev_avg
            if has_cum_field and self.self_score is not None:
                self.custom_cumulative_self_score = flt(
                    (sum(prev_scores) + flt(self.self_score)) / (len(prev_scores) + 1), 3
                )
        else:
            if has_prev_field:
                self.custom_previous_self_score = 0.0
            if has_cum_field:
                self.custom_cumulative_self_score = flt(self.self_score or 0.0, 3)

    # Custom validation: Check self appraisal date limit for employees
    if self.appraisal_cycle:
        cycle_doc = frappe.get_doc("Appraisal Cycle", self.appraisal_cycle)
        if cycle_doc.custom_self_appraisal_end_date:
            # pyrefly: ignore [missing-import]
            from frappe.utils import getdate, today, formatdate

            # Check if the current user is the employee of this appraisal
            employee_user = frappe.db.get_value("Employee", self.employee, "user_id")
            if employee_user == frappe.session.user:
                if getdate(today()) > getdate(cycle_doc.custom_self_appraisal_end_date):
                    frappe.throw(
                        frappe._("Self Appraisal period ended on {0}. You are not allowed to save or submit this appraisal.")
                        .format(formatdate(cycle_doc.custom_self_appraisal_end_date))
                    )


Appraisal.validate = custom_validate


def custom_before_submit(self):
    if self.appraisal_cycle:
        cycle_doc = frappe.get_doc("Appraisal Cycle", self.appraisal_cycle)

        # 1. KRA Justification / Comment mandatory check
        if cycle_doc.get("custom_kra_comment_mandtory"):
            for entry in self.get("self_ratings") or []:
                if not entry.custom_justification or not entry.custom_justification.strip():
                    kra_label = entry.custom_kra_title or entry.criteria or f"Row #{entry.idx}"
                    frappe.throw(
                        frappe._("Please provide justification for all KRAs before submitting the appraisal. Missing justification for: {0}").format(kra_label)
                    )

        # 2. Review Questions mandatory check (only if questions are enabled in the cycle)
        if cycle_doc.get("custom_question") and cycle_doc.get("custom_question_answer_mandatory"):
            for entry in self.get("custom_question_child_table") or []:
                if not entry.employee_ans_in_discriptive or not entry.employee_ans_in_discriptive.strip():
                    q_label = entry.question or entry.title or f"Row #{entry.idx}"
                    frappe.throw(
                        frappe._("Please answer all questions before submitting the appraisal. Missing answer for: {0}").format(q_label)
                    )


Appraisal.before_submit = custom_before_submit


def _get_year_date_range(ref_date=None, company=None):
    # pyrefly: ignore [missing-import]
    from frappe.utils import getdate, today

    ref = getdate(ref_date or today())
    try:
        # pyrefly: ignore [missing-import]
        from erpnext.accounts.utils import get_fiscal_year

        fy = get_fiscal_year(ref, company=company, as_dict=True)
        if fy and fy.year_start_date and fy.year_end_date:
            return getdate(fy.year_start_date), getdate(fy.year_end_date)
    except Exception:
        pass

    return getdate(f"{ref.year}-01-01"), getdate(f"{ref.year}-12-31")


@frappe.whitelist()
def get_previous_self_scores(employee, current_appraisal=None, start_date=None, company=None):
    if not employee:
        return {"previous_appraisals": [], "previous_avg_score": None, "latest_previous_score": None}

    if not start_date and current_appraisal and frappe.db.exists("Appraisal", current_appraisal):
        start_date = frappe.db.get_value("Appraisal", current_appraisal, "start_date")
    if not company and current_appraisal and frappe.db.exists("Appraisal", current_appraisal):
        company = frappe.db.get_value("Appraisal", current_appraisal, "company")

    year_start, year_end = _get_year_date_range(start_date, company)

    filters = {
        "employee": employee,
        "docstatus": 1,
        "start_date": ["between", [year_start, year_end]],
    }
    if current_appraisal:
        filters["name"] = ["!=", current_appraisal]

    prev_list = frappe.get_all(
        "Appraisal",
        filters=filters,
        fields=["name", "appraisal_cycle", "self_score", "start_date", "creation"],
        order_by="start_date asc, creation asc",
    )

    if not prev_list:
        filters["docstatus"] = ["<", 2]
        prev_list = frappe.get_all(
            "Appraisal",
            filters=filters,
            fields=["name", "appraisal_cycle", "self_score", "start_date", "creation"],
            order_by="start_date asc, creation asc",
        )

    scores = [flt(a.self_score) for a in prev_list if a.self_score is not None]
    avg_score = flt(sum(scores) / len(scores), 3) if scores else None
    latest_score = flt(scores[-1], 3) if scores else None

    return {
        "previous_appraisals": prev_list,
        "previous_avg_score": avg_score,
        "latest_previous_score": latest_score,
    }


@frappe.whitelist()
def get_previous_self_score(employee, current_appraisal=None):
    data = get_previous_self_scores(employee, current_appraisal=current_appraisal)
    return data.get("previous_avg_score")