# Lesson: How `import_relationships` Builds Relationships

We'll start with the basic ideas, write the query by hand for one real row of your data, and then look at the reusable version in `setUp.py`.

---

## Part 1: What a graph is

A graph has two kinds of things:

- **Nodes** are the "things", like a Part, an Assembly or a Supplier. Each node has a **label** (its type, such as `Part`) and **properties** (key-value data, such as `part_name: "Drawer Front"`).
- **Relationships** are the connections between nodes. Each one has a **type** (such as `Is_Part_Of`), a **direction** (it points from one node to another), and it can have properties too.

Cypher is Neo4j's query language. Its syntax looks like a drawing of the graph:

```
(p:Part)-[r:Is_Part_Of]->(a:Assembly)
```

| Piece | Meaning |
|---|---|
| `( )` | A node. The round brackets look like a circle. |
| `p:Part` | `p` is a variable name you pick. `Part` is the label. |
| `-[ ]->` | A relationship. The arrow shows its direction. |
| `r:Is_Part_Of` | `r` is a variable. `Is_Part_Of` is the relationship type. |

You can read that line out loud as "a Part that is part of an Assembly."

---

## Part 2: The job, using one real row

Here is one row from `parts.csv`:

```
part_id,part_name,quantity,assembly_id
S-1074,Drawer Front,1,A-1062
```

By the time this function runs, `import_nodes` has already created the nodes, so these two exist separately with no connection:

```
(:Part {part_id: "S-1074"})        (:Assembly {assembly_id: "A-1062"})
```

The CSV row tells us they belong together. The job is to draw the arrow between them:

```
(:Part {part_id: "S-1074"})-[:Is_Part_Of {quantity: "1"}]->(:Assembly {assembly_id: "A-1062"})
```

**The key idea:** the CSV row doesn't contain the relationship directly. It has two IDs side by side. We use those IDs to find the two nodes, then connect them.

---

## Part 3: Writing it by hand for one row

Before any CSV loading, here is the simplest version:

```cypher
MATCH (from_node:Part {part_id: "S-1074"}),
      (to_node:Assembly {assembly_id: "A-1062"})
MERGE (from_node)-[r:Is_Part_Of]->(to_node)
SET r.quantity = "1"
```

Line by line:

**`MATCH (from_node:Part {part_id: "S-1074"})`**
`MATCH` means "find existing data that fits this pattern." The `{part_id: "S-1074"}` part is a filter: only Part nodes whose `part_id` is `"S-1074"`. The node it finds is stored in the variable `from_node`.

**`, (to_node:Assembly {assembly_id: "A-1062"})`**
The comma adds a second thing to find in the same `MATCH`. This one is stored in `to_node`.

**`MERGE (from_node)-[r:Is_Part_Of]->(to_node)`**
`MERGE` means "make sure this pattern exists: create it if it's missing, reuse it if it's already there." Because `from_node` and `to_node` are already bound, the only thing that can be missing is the arrow, so that's what `MERGE` creates.

**`SET r.quantity = "1"`**
This puts a property on the relationship.

### Why MATCH for the nodes and MERGE for the relationship?

Three keywords are easy to mix up:

| Keyword | If the pattern exists | If it doesn't exist |
|---|---|---|
| `MATCH` | finds it | the row produces nothing |
| `CREATE` | makes a duplicate | creates it |
| `MERGE` | reuses it | creates it |

- We use **MATCH for the nodes** because we don't want new nodes here. If part `S-1074` doesn't exist, that means bad data, and we shouldn't quietly invent a half-empty Part.
- We use **MERGE for the relationship** so running the script twice doesn't give you two identical arrows. Code that's safe to re-run like this is called **idempotent**.

> ⚠️ **A trap for beginners:** if `MATCH` finds nothing, Cypher doesn't raise an error. That row just does nothing. A typo in an ID or a label means relationships are silently missing.

---

## Part 4: Doing it for every row with `LOAD CSV`

Now let's do the same thing for every row of the file:

```cypher
LOAD CSV WITH HEADERS FROM "file:///parts.csv" AS row
MATCH (from_node:Part {part_id: row.part_id}),
      (to_node:Assembly {assembly_id: row.assembly_id})
MERGE (from_node)-[r:Is_Part_Of]->(to_node)
SET r.quantity = row.quantity
```

**`LOAD CSV WITH HEADERS FROM "file:///parts.csv" AS row`**

- This reads the file one line at a time.
- `WITH HEADERS` uses the first line as column names, so each `row` is a map like `{part_id: "S-1074", part_name: "Drawer Front", quantity: "1", assembly_id: "A-1062"}`.
- `file:///` means Neo4j's **import folder**, not your project folder. That's why the CSVs have to be copied there.
- Every value comes in as a **string**, so `quantity` is `"1"`, not `1`.

Everything after `LOAD CSV` runs **once per row**. The hard-coded `"S-1074"` from Part 3 has simply become `row.part_id`.

---

## Part 5: The version in `setUp.py`

The code in `setUp.py` does the same thing, but it's a **template**. One function handles `Contains`, `Is_Part_Of` and `Supplied_By`:

```python
query = f"""LOAD CSV WITH HEADERS FROM "file:///" + $source_file AS row
CALL (row) {{
    MATCH (from_node:$($from_node_label) {{ {from_node_column} : row[$from_node_column] }}),
          (to_node:$($to_node_label) {{ {to_node_column} : row[$to_node_column] }} )
    MERGE (from_node)-[r:$($relationship_type)]->(to_node)
    FOREACH (k IN $properties | SET r[k] = row[k])
}} IN TRANSACTIONS OF 1000 ROWS
"""
```

It looks scary, but it uses only four new ideas.

### New idea 1: Two things fill in blanks, at two different times

This trips up almost everyone at first. Look at the letter `f` before the string: this is a Python **f-string**.

**Step A: Python fills in blanks while building the string.**

- `{from_node_column}` in single curly braces is replaced by Python with the actual text, such as `part_id`.
- `{{` and `}}` in double braces are Python's way of writing a literal `{` or `}`. Cypher needs real curly braces for maps, so they have to be escaped.

**Step B: Neo4j fills in blanks while running the query.**

- Anything starting with `$`, such as `$source_file` or `$properties`, is a **Cypher parameter**. Neo4j fills these from the dictionary passed to `send_query`.

For the `Is_Part_Of` rule, after Python's step, the text sent to Neo4j is:

```cypher
MATCH (from_node:$($from_node_label) { part_id : row[$from_node_column] }),
      (to_node:$($to_node_label) { assembly_id : row[$to_node_column] })
```

Then Neo4j fills in `$from_node_label = "Part"`, `$from_node_column = "part_id"`, and so on.

**Why use both?** Parameters are safer and faster, so you use them wherever Cypher allows. Cypher doesn't allow a parameter as a *property key* inside `{ key: value }`, so the key has to go into the text itself, and Python does that.

### New idea 2: Dynamic labels with `$(...)`

```cypher
(from_node:$($from_node_label))
```

Normally you write the label directly: `(from_node:Part)`. `:$(expression)` means "use whatever this expression evaluates to as the label." Here that's the `"Part"` parameter. `[r:$($relationship_type)]` does the same for the relationship type.

This is a newer Cypher feature and needs **Neo4j 5.26 or later**. On older versions you had to paste labels into the string, the same way Python pastes the property keys.

### New idea 3: `row[...]` instead of `row.something`

```cypher
row[$from_node_column]    -- same as row["part_id"], same as row.part_id
```

A dot needs a fixed name written in the query. Square brackets accept any expression, including a parameter. It's the same as `dict["key"]` in Python.

### New idea 4: `FOREACH` for looping over properties

```cypher
FOREACH (k IN $properties | SET r[k] = row[k])
```

This is like a Python loop:

```python
for k in properties:
    r[k] = row[k]
```

For `Supplied_By`, `$properties` is `["supplier_name", "lead_time_days", "unit_cost", ...]`, so every one of those columns gets copied onto the relationship. The `|` separates "what to loop over" from "what to do each time."

### Bonus: `CALL (row) { ... } IN TRANSACTIONS OF 1000 ROWS`

This is about performance, not logic. Everything inside `{ }` runs as before, but Neo4j **commits every 1000 rows** instead of holding the whole file in one huge transaction. Without it, a file with a million rows could run out of memory.

- `(row)` passes the `row` variable into the inner block.
- One catch: this only works in an "auto-commit" query, meaning a plain `session.run()`. That's exactly what `neo4j_for_adk` uses, so it works here.

---

## Part 6: Following one row all the way through

Take the `Supplied_By` rule and this row from `part_supplier_mapping.csv`:

```
S-1074,Drawer Front,SUP-001,nordic Wood Industries,8,$42.73,14,yes
```

1. `row` = `{part_id: "S-1074", supplier_id: "SUP-001", lead_time_days: "8", unit_cost: "$42.73", ...}`
2. `MATCH` finds `(:Part {part_id: "S-1074"})` and `(:Supplier {supplier_id: "SUP-001"})`.
3. `MERGE` draws `(part)-[:Supplied_By]->(supplier)`.
4. `FOREACH` copies `supplier_name`, `lead_time_days`, `unit_cost`, `minimum_order_quantity` and `preferred_supplier` onto that arrow.

The next row of the file is S-1074 again, but with SUP-011. Because `to_node` is a different Supplier, `MERGE` draws a **second, separate** arrow. One part now has two suppliers, and each arrow carries its own cost and lead time. This shows why graphs are useful: facts about the *connection* (price, lead time) live on the connection itself.

---

## Part 7: Two hidden assumptions in this template

1. **The CSV column name must match the node's property name.** `from_node_column` is used both as the property key (`{part_id: ...}`) and as the CSV column (`row["part_id"]`). That works for your data, but a CSV with `partID` and a node with `part_id` would match nothing, silently.
2. **Everything is stored as text.** `unit_cost` ends up as `"$42.73"` and `lead_time_days` as `"8"`. A query like `WHERE r.lead_time_days < 10` would compare text, not numbers. Later you'd convert with `toInteger(row.lead_time_days)` or `toFloat(...)`.

---

## Homework: try these in Neo4j Browser once the database is running

**1.** Find all parts of assembly A-1062:

```cypher
MATCH (p:Part)-[:Is_Part_Of]->(a:Assembly {assembly_id: "A-1062"})
RETURN p.part_name, a.assembly_name
```

**2.** Draw a picture of a product and everything under it. Returning `path` makes the Browser show the graph:

```cypher
MATCH path = (:Product)-[:Contains]->(:Assembly)<-[:Is_Part_Of]-(:Part)-[:Supplied_By]->(:Supplier)
RETURN path LIMIT 25
```

Notice the `<-` in the middle. `Is_Part_Of` points from Part to Assembly, so you walk against the arrow there.

**3.** Test yourself: which supplier offers part S-1074 at the lowest cost? Hint: `ORDER BY r.unit_cost`, but remember assumption 2. Why could sorting `"$42.73"` and `"$134.00"` as text give the wrong answer?

**4.** Test yourself: if you changed `MERGE` to `CREATE` in `import_relationships` and ran `setUp.py` twice, what would you see?
