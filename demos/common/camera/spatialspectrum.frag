#version 450

layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 1) in vec2 beamspaceCoord;
layout(location = 2) in vec4 beamspacePolarization;
layout(location = 0) out vec4 fragmentColor;
layout(binding=1) uniform sampler2D spatialSpectrumCanvasSource;
layout(binding=3) uniform sampler2D cameraImage;

layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;

	int rawBeamspace;
	int flipCamera;
	int flipOverlay;
	vec2 fov;
	float time;
	int polarizationVisible;
	float gridSpacing;
	float azimuthCorrection;
	float elevationCorrection;
	vec2 polarizationTexelSize;
    int renderStyle;
	vec2 overlaySize;
};

// Constants for polarization mode
float pol_oscillation_freq = 2.0;  // Frequency of polarization oscillation
float pointRadius = gridSpacing / 8.0;           // Radius of the polarization points in pixels

vec3 rotateElevation(vec3 direction, float angle) {
	float c = cos(angle);
	float s = sin(angle);
	return vec3(direction.x, c * direction.y + s * direction.z, -s * direction.y + c * direction.z);
}

vec3 rotateAzimuth(vec3 direction, float angle) {
	float c = cos(angle);
	float s = sin(angle);
	return vec3(c * direction.x + s * direction.z, direction.y, -s * direction.x + c * direction.z);
}

// Converts FFT beamspace coordinates (ranging from -0.5 to 0.5) into normalized camera coordinates.
vec2 FFTBeamspaceToCameraPixel(vec2 beamspace) {
	vec2 directionXY = 2.0 * vec2(-beamspace.x, beamspace.y);
	float xySquared = dot(directionXY, directionXY);
	if (xySquared >= 1.0)
		return vec2(-1.0);

	vec3 direction = vec3(directionXY, sqrt(max(1.0 - xySquared, 0.0)));
	// Undo the array-to-camera alignment rotations in reverse order.
	direction = rotateAzimuth(direction, -radians(azimuthCorrection));
	direction = rotateElevation(direction, -radians(elevationCorrection));
	if (direction.z <= 1e-6)
		return vec2(-1.0);

	vec2 slopes = direction.xy / direction.z;
	return 0.5 + 0.5 * slopes / tan(radians(fov) / 2.0);
}

// Each corner of the current grid cell follows the same local ellipse.
float distanceToCorner(vec2 position) {
	return length(min(abs(position), abs(vec2(gridSpacing) - position)));
}

void main() {
	// Sample at each displayed pixel. A narrow peak can fall entirely between
	// mesh vertices when a wide-angle camera projects it into a small area.
	vec4 beamspaceColor = texture(spatialSpectrumCanvasSource, beamspaceCoord);
	vec2 sourceCoord = vec2(flipCamera == 1 ? 1 - qt_TexCoord0.x : qt_TexCoord0.x, qt_TexCoord0.y);
	if (rawBeamspace == 1) {
		// Look up the direction shown at this pixel. The picture is mirrored
		// relative to the directions if only one of the two is flipped.
		sourceCoord = FFTBeamspaceToCameraPixel(beamspaceCoord - 0.5);
		if (flipCamera != flipOverlay)
			sourceCoord.x = 1.0 - sourceCoord.x;
	}

	vec4 s = texture(cameraImage, sourceCoord);
	if (rawBeamspace == 1 && (sourceCoord.x < 0 || sourceCoord.x > 1 || sourceCoord.y < 0 || sourceCoord.y > 1))
		s = vec4(0.0);

	if (renderStyle == 1) {
        float heat = beamspaceColor.g;
        vec3 color = mix(vec3(0.05, 0.75, 1.0), vec3(1.0, 0.95, 0.2), smoothstep(0.2, 0.95, heat));
        fragmentColor = vec4(mix(s.rgb, color, 0.85 * heat), 1.0) * qt_Opacity;
        return;
    }
    float gray = dot(s.rgb, vec3(0.21, 0.71, 0.07));


	float totalContribution = 1.0;

    // Missing/unpolarized estimates have zero Jones amplitude. Suppress dots
    // there, including the half-byte quantization error in the zero encoding.
    vec4 jones = beamspacePolarization * 2.0 - 1.0;
	// dot/trace overlay, only visible in polarization "show" mode
	if (polarizationVisible == 1 && dot(jones, jones) > 0.0001) {
		// Not gl_FragCoord: its vertical direction depends on the graphics API.
		vec2 local = mod(qt_TexCoord0 * overlaySize, gridSpacing);
		// H and V point right and up seen from the antenna side. The camera looks
		// from behind the array, where H points left. Texture coordinates point down.
		vec2 axes = 0.5 * gridSpacing * vec2(flipOverlay == 1 ? 1.0 : -1.0, -1.0);
		vec2 re = axes * jones.xz;
		vec2 im = axes * jones.yw;
		const float turn = 6.28318530718;
		float currentPhase = mod(pol_oscillation_freq * time, turn);
		float minDist = distanceToCorner(local - re * cos(currentPhase) + im * sin(currentPhase));

		float traceContribution = 0.0;
		float traceRadius = 0.5 * pointRadius + 1.0;
		// Skip pixels beyond the ellipse's maximum excursion along either axis.
		vec2 excursion = sqrt(re * re + im * im);
		if (all(lessThan(min(local, gridSpacing - local), excursion + traceRadius))) {
			const int numSamples = 48;
			for (int i = 0; i < numSamples; i++) {
				float phase = float(i) * (turn / float(numSamples));
				float d = distanceToCorner(local - re * cos(phase) + im * sin(phase));
				if (d < traceRadius) {
					float spatialFade = 1.0 - smoothstep(0.0, traceRadius, d);
					float timeFade = exp(-0.6 * mod(currentPhase - phase, turn));
					traceContribution = max(traceContribution, spatialFade * timeFade);
				}
			}
		}

		float glowContribution = 0.4;
		float pointContribution = minDist < pointRadius ? (pointRadius - minDist) / pointRadius : glowContribution;
		// Combine the dot and trace, trace is dimmer than the dot itself
		totalContribution = max(pointContribution, traceContribution * 0.6 + glowContribution);
	}

	fragmentColor = vec4(gray * 0.25 + 0.5 * s.r, gray * 0.25 + 0.5 * s.g, gray * 0.25 + 0.5 * s.b, s.a) + beamspaceColor * totalContribution;
}
