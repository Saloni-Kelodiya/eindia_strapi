// Find a record by name, or create it - safe when two saves create the same name at the same moment
// (e.g. two AI Writer drafts both adding the new tag "OTT Releases 2026"). Without this the second create fails
// with "name: This attribute must be unique" and the whole draft is not saved.

export const isUniqueError = (e: any) =>
  /unique/i.test(String(e?.message || '')) ||
  (e?.details?.errors || []).some((x: any) => /unique/i.test(String(x?.message || '')));

const clean = (value: string) => String(value || '').replace(/\s+/g, ' ').trim();

/**
 * documentId of the record whose `field` equals `name` (case-insensitive), created with `data` when missing.
 * Returns null only when the create is refused as a duplicate and the existing record still cannot be found.
 */
export const findOrCreateNamed = async (
  strapi: any,
  uid: string,
  name: string,
  data: Record<string, any> | (() => Promise<Record<string, any>>) = {},
  opts: { field?: string; status?: 'published' } = {},
): Promise<string | null> => {
  const field = opts.field || 'name';
  const value = clean(name);
  if (!value) return null;
  const find = async () => {
    const docs = strapi.documents(uid);
    const row =
      (await docs.findFirst({ filters: { [field]: { $eqi: value } }, fields: [field] })) ||
      (await docs.findFirst({ filters: { [field]: value }, fields: [field] }));
    return row?.documentId as string | undefined;
  };
  const existing = await find();
  if (existing) return existing;
  try {
    const extra = typeof data === 'function' ? await data() : data;
    const doc = await strapi.documents(uid).create({ data: { [field]: value, ...extra }, ...(opts.status ? { status: opts.status } : {}) });
    return doc.documentId as string;
  } catch (e: any) {
    if (!isUniqueError(e)) throw e;
    // Someone else created it a moment ago (or the database sees the names as equal): use that record.
    await new Promise((r) => setTimeout(r, 300));
    return (await find()) ?? null;
  }
};
