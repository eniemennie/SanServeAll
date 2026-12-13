# Material Demand Estimation: Data Source (Revision #78)

## What it actually measures

For raw materials (as opposed to finished goods or packaging),
`compute_average_daily_demand` sums `IngredientUsage.quantity_used`
rows linked to `ProductionRecord`s over the trailing demand window
(default 30 days) -- i.e. it measures **actual production consumption**:
how much of a material the Commissary genuinely used making things,
not a theoretical figure.

## What it deliberately does NOT do

- **Not recipe-derived.** There is no "standard recipe quantity x units
  produced" calculation anywhere in this path. If a recipe calls for
  200g of flour per batch but the Commissary actually used 220g on a
  given run (spillage, a slightly oversized batch, a recipe tweak),
  the 220g actually recorded in `IngredientUsage` is what counts toward
  demand -- not the theoretical 200g.
- **Not equated with finished-good sales demand.** A material's demand
  is driven by how much production actually happened, which is not
  the same number as how many of the corresponding finished good
  actually sold (production can run ahead of or behind sales for
  legitimate operational reasons -- batching, shelf life, holiday
  prep, etc.).

## Why this is the right choice, not a gap

Using actual recorded consumption is more honest than a recipe-derived
estimate would be: it reflects what really happened in the Commissary,
including any real-world variance from the nominal recipe, rather than
a number that looks precise but could silently drift from reality if a
recipe is ever adjusted without the demand-estimation logic being
updated to match.

## Manuscript correction

Document explicitly that material demand is sourced from
`IngredientUsage.quantity_used` (actual production consumption), not
from a bill-of-materials/recipe calculation and not from finished-good
sales figures. No source code changed.
