import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "AGENTWISE — Agent Evaluation & Observability",
  description: "Trace, evaluate and regression-test LLM agents. Demo data is synthetic and labelled.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
