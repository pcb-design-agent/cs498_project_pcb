# main.py
import yaml
from agent import CircuitAgent


def main():
    print("=== AI PCB Design Agent ===")

    # Step 1: Get circuit requirements from user
    user_input = input("Describe the circuit you want to build: ")

    # Step 2: Display the requirements
    print("\nCircuit requirements:")
    print(user_input)

    # Step 3: Generate circuit (implement later)
    # circuit = generate_circuit(user_input)

    # Step 4: Verify circuit (implement later)
    # result = verify_circuit(circuit)

    # Step 5: Fix errors if necessary (implement later)


if __name__ == "__main__":
    main()