#veil:buffer veil:camera VeilCamera

layout(location = 0) in vec3 Position;
layout(location = 1) in vec3 Color;
layout(location = 2) in float Seed;
layout(location = 3) in float BirthTime;
layout(location = 4) in float Lifetime;

uniform vec3 OriginMinusCamera;
uniform float PointScale;
uniform float Time;

out vec3 pointColor;
out float pointAlpha;

float hash11(float n) {
    return fract(sin(n * 12.9898) * 43758.5453);
}

vec3 hash31(float n) {
    return vec3(
            hash11(n),
            hash11(n + 17.13),
            hash11(n + 41.71));
}

void main() {
    float age = Time - BirthTime;
    if (age < 0.0 || age > Lifetime) {
        gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
        gl_PointSize = 0.0;
        pointAlpha = 0.0;
        pointColor = Color;
        return;
    }

    float life = clamp(age / max(Lifetime, 0.001), 0.0, 1.0);
    vec3 randomDirection = hash31(Seed * 0.173) * 2.0 - 1.0;
    vec3 velocity = randomDirection * 0.009;
    vec3 jitter = vec3(
            sin(age * 0.21 + Seed * 6.283),
            cos(age * 0.17 + Seed * 4.712),
            sin(age * 0.19 + Seed * 5.123)) * 0.012;

    vec3 world = OriginMinusCamera + Position + velocity * age + jitter;
    gl_Position = VeilCamera.ProjMat * VeilCamera.ViewMat * vec4(world, 1.0);

    float growth = smoothstep(0.0, 0.3, life);
    gl_PointSize = clamp(
            PointScale * growth / max(gl_Position.w, 0.001),
            1.0, 64.0);

    float fadeIn = smoothstep(0.0, 0.08, life);
    float fadeOut = 1.0 - smoothstep(0.62, 1.0, life);
    pointAlpha = 0.5 * fadeIn * fadeOut;
    pointColor = Color;
}
