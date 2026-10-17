# agent.py
class CircuitAgent:
    def __init__(self, task, tools, max_iterations=10):
        self.task = task
        self.tools = tools
        self.max_iterations = max_iterations
        self.state = {"netlist": None, "last_result": None, "history": []}

    def run(self):
        for i in range(self.max_iterations):
            decision = self.ask_llm()          # what should we do next?
            outcome = self.execute(decision)    # run the chosen tool
            self.update_state(outcome)
            if self.is_passing():
                return {"status": "pass", "iterations": i+1, "netlist": self.state["netlist"]}
        return {"status": "fail", "iterations": self.max_iterations}

    def ask_llm(self):
        ...  # send state + task + available tools to the LLM, get back a decision

    def execute(self, decision):
        ...  # call self.tools[decision["tool"]](**decision["args"])

    def update_state(self, outcome):
        ...

    def is_passing(self):
        ...  # compare self.state["last_result"] against self.task's pass_condition