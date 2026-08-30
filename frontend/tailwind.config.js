/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,jsx}"],
  theme: {
    extend: {
      colors: {
        bg:      "#080B11",
        surface: "#0F1318",
        "surface-2": "#161B24",
        border:  "#1E2530",
        "border-bright": "#2D3748",
        text: { primary: "#E6E8EB", secondary: "#7A8394", muted: "#4A5568" },
        accent:  "#4F9DDE",
        "accent-2": "#6B5EE8",
        success: "#3FB950",
        warning: "#D29922",
        danger:  "#F85149",
        purple:  "#A371F7",
        cyan:    "#39D0D8",
      },
      fontFamily: {
        sans: ["IBM Plex Sans", "system-ui", "sans-serif"],
        mono: ["IBM Plex Mono", "ui-monospace", "monospace"],
      },
      animation: {
        "pulse-slow":   "pulse 3s cubic-bezier(0.4,0,0.6,1) infinite",
        "pulse-fast":   "pulse 1s cubic-bezier(0.4,0,0.6,1) infinite",
        "spin-slow":    "spin 3s linear infinite",
        "fade-in":      "fadeIn 0.3s ease-out",
        "slide-up":     "slideUp 0.3s ease-out",
        "glow":         "glow 2s ease-in-out infinite alternate",
        "progress":     "progress 1.5s ease-in-out infinite",
        "shimmer":      "shimmer 2s linear infinite",
        "bounce-dot":   "bounceDot 1.4s ease-in-out infinite",
      },
      keyframes: {
        fadeIn:    { "0%": { opacity: "0" },                   "100%": { opacity: "1" } },
        slideUp:   { "0%": { opacity: "0", transform: "translateY(8px)" }, "100%": { opacity: "1", transform: "translateY(0)" } },
        glow:      { "0%": { boxShadow: "0 0 4px rgba(79,157,222,0.2)" }, "100%": { boxShadow: "0 0 16px rgba(79,157,222,0.6)" } },
        progress:  { "0%": { transform: "translateX(-100%)" }, "100%": { transform: "translateX(400%)" } },
        shimmer:   { "0%": { backgroundPosition: "-200% 0" },  "100%": { backgroundPosition: "200% 0" } },
        bounceDot: {
          "0%, 80%, 100%": { transform: "scale(0)", opacity: "0.3" },
          "40%":           { transform: "scale(1)", opacity: "1" },
        },
      },
      backgroundImage: {
        "gradient-radial":  "radial-gradient(var(--tw-gradient-stops))",
        "gradient-conic":   "conic-gradient(from 180deg at 50% 50%, var(--tw-gradient-stops))",
        "grid-pattern":     "linear-gradient(rgba(79,157,222,0.03) 1px, transparent 1px), linear-gradient(90deg, rgba(79,157,222,0.03) 1px, transparent 1px)",
      },
      backgroundSize: {
        "grid": "24px 24px",
      },
      boxShadow: {
        "accent": "0 0 20px rgba(79,157,222,0.15)",
        "glow-sm": "0 0 8px rgba(79,157,222,0.25)",
        "card":   "0 1px 3px rgba(0,0,0,0.5), 0 1px 2px rgba(0,0,0,0.4)",
        "card-hover": "0 4px 16px rgba(0,0,0,0.6), 0 0 0 1px rgba(79,157,222,0.1)",
      },
    },
  },
  plugins: [],
}
