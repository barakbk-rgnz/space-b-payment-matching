# Before going live at a real client

The prototype answers "can this work". These questions decide whether it works *here*. Assumptions made so far are marked.

**With the accountant, first morning, watching a real matching session**
1. How many payments make up the 4 hours, and which ones eat the time? *[Assumed: about 30 a day, and that the unclear minority takes most of the time]*
2. What do you do today when nothing fits? Who do you ask, and how long does it take?
3. Which customers never quote a number? Which pay for others?
4. Show me a match you got wrong once. How was it found?

**With the controller**
1. Above which amount must a person always look? *[Assumed: 100,000]*
2. How much bank charge may be written off without asking? *[Assumed: 25]*
3. Is one approval enough for write-offs and large amounts? *[Assumed: yes. Two-person approval is not built]*

**With the SAP team**
1. S/4HANA Cloud, on-premise or ECC? Is SAP_COM_0002 available?
2. Where does the bank statement run post unclear receipts today?
3. Which reason codes exist for bank charges and discount differences?

## Rollout
| Step | What happens | Move on when |
|---|---|---|
| 1. Look back | Run on 3 months of closed payments, compare with what was really booked | Fewer wrong greens than the team's own correction rate |
| 2. Shadow | Runs daily, posts nothing, accountant compares | Two weeks with no wrong green |
| 3. Assist | Accountant clicks every match, push to SAP is on | The team asks for more |
| 4. Automatic | Green posts by itself, with a daily sample check | Reviewed every month |

Step 1 is the honest test. Until then, all numbers here come from data I generated.
