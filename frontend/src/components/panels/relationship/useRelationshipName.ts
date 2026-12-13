import { useViewRelationshipTypes } from '@/hooks/useViewSchema'
import { relationshipCopy } from './relationshipModel'

/** How the ontology (or this app) names a relationship type, for a reader. */
export function useRelationshipName(type: string): string {
  return relationshipCopy(type, useViewRelationshipTypes()).label
}
