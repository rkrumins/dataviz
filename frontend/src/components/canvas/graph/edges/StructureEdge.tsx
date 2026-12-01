/**
 * The tree arrangement's structure line: from an open card down (or across) to what it holds. A
 * quiet orthogonal connector, so lineage — drawn in colour over it — stays the loudest thing on the
 * board.
 */
import { memo } from 'react'
import { BaseEdge, getSmoothStepPath, type EdgeProps } from '@xyflow/react'

export const StructureEdge = memo(function StructureEdge(props: EdgeProps) {
  const [path] = getSmoothStepPath({
    sourceX: props.sourceX, sourceY: props.sourceY, sourcePosition: props.sourcePosition,
    targetX: props.targetX, targetY: props.targetY, targetPosition: props.targetPosition,
    borderRadius: 10, offset: 18,
  })
  return <BaseEdge id={props.id} path={path} className="gx-structure-edge" interactionWidth={0} />
})
