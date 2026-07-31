import type { WorkflowTemplate } from "../lib/api";

type Props = { templates: WorkflowTemplate[]; loading?: boolean; onSelect: (template: WorkflowTemplate) => void };

export function TemplateGrid({ templates, loading, onSelect }: Props) {
  if (loading) return <div className="skeleton-grid" aria-label="Loading templates"><span /><span /><span /></div>;
  if (!templates.length) return <div className="empty-state"><b>No templates available</b><p>The template catalog could not be loaded.</p></div>;
  return (
    <div className="template-grid">
      {templates.map((template) => (
        <article className="template-card" key={template.id}>
          <div className="template-top"><span className="template-icon" aria-hidden="true">{template.name.slice(0, 2).toUpperCase()}</span><span className={`risk ${template.risk_level}`}>{template.risk_level} risk</span></div>
          <p className="overline">{template.category}</p>
          <h3>{template.name}</h3>
          <p>{template.description}</p>
          <ul>{template.expected_actions.map((action) => <li key={action}>{action}</li>)}</ul>
          <button className="secondary wide" onClick={() => onSelect(template)}>Use template</button>
        </article>
      ))}
    </div>
  );
}
