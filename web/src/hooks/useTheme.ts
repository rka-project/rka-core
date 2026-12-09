import { createContext, useContext } from "react"

export type Theme = "light" | "dark" | "system"

export type ThemeContextValue = {
  theme: Theme
  setTheme: (theme: Theme) => void
  resolved: "light" | "dark"
}

export const THEME_STORAGE_KEY = "rka.theme"

export const ThemeContext = createContext<ThemeContextValue | null>(null)

export function useTheme() {
  const ctx = useContext(ThemeContext)
  if (!ctx) throw new Error("useTheme must be used within ThemeProvider")
  return ctx
}
