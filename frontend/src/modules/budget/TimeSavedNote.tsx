import { assumptionLines, monthLine, showTimeSaved, timeSavedLine } from "./timeSaved";
import type { Assumption, MonthTotals, TimeSavedStat } from "./timeSaved";
import "./budget.css";

/** "How is this estimated?" — a tooltip (hover or keyboard focus) listing the baseline assumptions. */
function HowEstimated({ assumptions }: { assumptions: Assumption[] }) {
  return (
    <span className="time-saved-tip" tabIndex={0}>
      How is this estimated?
      <span role="tooltip" className="time-saved-tip-body">
        <strong>Estimated by hand:</strong>
        {assumptionLines(assumptions).map((line) => <span className="tip-line" key={line}>{line}</span>)}
        Time saved = that total minus the time you actually spent here, from your request to approving the plan. It's an estimate, not a measurement.
      </span>
    </span>
  );
}

/** "Thyme planned your week in 4 min (about 66 min saved)". Renders nothing until a plan has been approved and logged. */
export function TimeSavedNote({ approved, stat }: { approved: boolean; stat: TimeSavedStat | null | undefined }) {
  if (!showTimeSaved(approved, stat) || !stat) return null;
  return (
    <div className="time-saved-note">
      {timeSavedLine(stat)} <HowEstimated assumptions={stat.assumptions} />
    </div>
  );
}

/** "Time saved this month: about N min across M plans" for the Budget page. */
export function MonthTimeSaved({ totals }: { totals: MonthTotals | null | undefined }) {
  const line = monthLine(totals);
  if (!totals) return null;
  return (
    <div className="time-saved-note">
      {line ?? "Time saved this month: no plans approved yet"} <HowEstimated assumptions={totals.assumptions} />
    </div>
  );
}
