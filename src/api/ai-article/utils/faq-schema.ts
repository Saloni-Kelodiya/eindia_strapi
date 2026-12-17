// FAQs se Google ka FAQPage JSON-LD banata hai. Frontend ise seedha
// <script type="application/ld+json"> me daal sakta hai.
export const buildFaqSchema = (faqs: any[] | null | undefined) => {
  const valid = (faqs || []).filter((faq) => faq?.question?.trim() && faq?.answer?.trim());
  if (valid.length === 0) return null;

  return {
    '@context': 'https://schema.org',
    '@type': 'FAQPage',
    mainEntity: valid.map((faq) => ({
      '@type': 'Question',
      name: faq.question.trim(),
      acceptedAnswer: {
        '@type': 'Answer',
        text: faq.answer.trim(),
      },
    })),
  };
};
