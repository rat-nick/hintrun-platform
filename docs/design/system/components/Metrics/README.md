# Metrics

A grid of labelled numbers for overviews: T-4 summary, A-1 spend, queue and totals.

`dl.hr-metrics` › `div.hr-metric` › `dt` label, `dd.hr-metric__value`, `dd.hr-metric__note`, optional `hr-meter` (spend against the monthly cap).

**Alarm:** `hr-metric--alarm` for stuck submissions on A-1 when the count is above zero: 2px vermillion border, siren icon, and a sentence saying what to do („Proverite radni proces.”). At zero, render it as a normal metric reading 0. Put the alarm metric first in the grid when it fires.

Only real numbers from the spec. No decorative stats.
