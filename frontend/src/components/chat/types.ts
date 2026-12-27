export interface ChatMessageUI {
  id: string;
  role: "user" | "assistant";
  content: string;
  streaming?: boolean;
}
