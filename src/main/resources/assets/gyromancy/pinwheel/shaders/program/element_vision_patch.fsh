in vec4 coverage0;
in vec4 coverage1;
in float coverage8;

layout(location = 0) out vec4 target0;
layout(location = 1) out vec4 target1;
layout(location = 2) out vec4 target2;

void main() {
    target0 = coverage0;
    target1 = coverage1;
    target2 = vec4(coverage8, 0.0, 0.0, 0.0);
}
