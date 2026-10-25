Turn the user's circuit request into a structured circuit. Do not write a KiCad file. Do not add an explanation.

Component type must be one of: resistor, capacitor, inductor, diode, led, voltage_source, ground.
Each component needs a unique reference, such as R1, C1, D1, LED1, V1, or GND1.
Use the value given by the user, such as 220, 10k, or 5V.

Write an endpoint as "reference.pin":
- Resistors, capacitors, inductors, diodes, and LEDs use pins 1 and 2. For an LED or diode, pin 1 is the anode and pin 2 is the cathode.
- A voltage source uses pins + and -.
- Ground may be written as GND, or as a component whose type is ground.

Each item in connections is an object with two directly connected endpoints, a and b.
outputs is an array. Each item has name and pin, and pin is the endpoint to label on the drawing. Use an empty array when there is no measurement point.

User requirement:
