Revise the circuit using the previous structured circuit and the verification result. Return the next complete structured circuit. Do not return a prose suggestion, and do not write a KiCad file.

Use the same component types, endpoint format, connections, and outputs as the initial generation prompt. The fields follow app/schemas/circuit.py.

The verification result distinguishes three failures:
- The tool did not run, such as a missing program or a timeout.
- The design is invalid, such as a bad netlist or a simulation that did not converge.
- The metric was missed: the simulation finished, but a measured value is outside the required range.

When the tool did not run, this prompt must not be used to ask for another circuit. The runner reports that failure directly.
When the design is invalid or a metric was missed, return one complete circuit that replaces the previous one.

User requirement:
Previous circuit:
Verification result:
