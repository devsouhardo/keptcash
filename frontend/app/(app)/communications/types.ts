export type Communication = {
  id: string;
  direction: "outbound" | "inbound";
  gmail_message_id: string | null;
  draft_body: string | null;
  sent_body: string | null;
  classification: string | null;
  classification_confidence: number | null;
  reject_reason: string | null;
  bounced_at: string | null;
  occurred_at: string;
  edited: boolean;
};

export type Attachment = {
  id: string;
  filename: string | null;
  doc_type: string | null;
  created_at: string;
};

export type ThreadResponse = {
  case_id: string;
  items: Communication[];
  attachments: Attachment[];
};
